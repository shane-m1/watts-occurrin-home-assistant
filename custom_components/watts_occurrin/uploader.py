"""Read the chosen sensors every minute and push one batch every five minutes."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, time, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later, async_track_utc_time_change
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api import WattsAuthError, WattsClient, WattsConnectionError, WattsError, WattsRateLimited
from .const import DOMAIN, MAX_BATCH_SAMPLES, PUSH_INTERVAL, PUSH_OFFSET_SECONDS, RETENTION
from .details import read_details
from .history import async_past_rows
from .meter import Meter
from .samples import Reader, build_batch

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
SAVE_DELAY = 15
# A slot this close to the allowed time waits for it rather than skipping to the next slot.
# Covers network jitter: the API times pushes by when they arrive, so a push sent exactly
# five minutes after the last can arrive a few milliseconds early and get a 429.
WAIT_FOR_ALLOWED = timedelta(seconds=60)
WAIT_PADDING = timedelta(milliseconds=200)
# Past readings only go in a push with at least this much room left, more than one slot can hold.
MIN_ROOM = 50
# Past days go once a day, after this local time: Home Assistant has added up yesterday's last hour by then.
PAST_DAYS_FROM = time(0, 15)


class Uploader:
    """Queues readings and pushes them, never more often than the API allows.

    The guarantee: two pushes that the API might have stored are always at least
    five minutes apart, even across restarts, because the time of each push is saved
    before it is sent. A 429 stores nothing, so the next push waits only for the
    time the API gave (nextPushAt or Retry-After).
    """

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, client: WattsClient, reader: Reader, meter: Meter
    ) -> None:
        """Set up, without starting the timers."""
        self.hass = hass
        self.entry = entry
        self.client = client
        self.reader = reader
        self.meter = meter
        # The local date (ISO) the past days' energy was last sent, and whether the API refused the energy.
        self.past_days_sent: str | None = None
        self.energy_refused = False
        # The same for the system's details, sent after each start and once a day.
        self.system_sent: str | None = None
        self.system_refused = False
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self.queue: list[dict[str, Any]] = []
        # Past five-minute readings still to send, when the API last asked for them, and the last ask that is done.
        # Kept in memory only: a restart reads them again, and sending one twice changes nothing.
        self.past_readings: list[dict[str, Any]] = []
        self.history_asked: str | None = None
        self.history_sent: str | None = None
        # The last push the API may have stored (accepted, or no answer), and the API's own next allowed time.
        self.last_push_at: datetime | None = None
        self.server_next_push_at: datetime | None = None
        self.last_success_at: datetime | None = None
        self.last_error: str | None = None
        self.auth_failed = False
        self._pushing = False
        self._unsubs: list[CALLBACK_TYPE] = []
        self._retry: CALLBACK_TYPE | None = None
        self._listeners: list[Callable[[], None]] = []

    async def async_start(self) -> None:
        """Load the saved queue and start the minute and five-minute timers."""
        saved = await self._store.async_load() or {}
        self.queue = [row for row in saved.get("queue", []) if isinstance(row, dict) and "t" in row and "m" in row]
        self.last_push_at = _parse(saved.get("last_push_at"))
        self.server_next_push_at = _parse(saved.get("server_next_push_at"))
        self.last_success_at = _parse(saved.get("last_success_at"))
        self.past_days_sent = saved.get("past_days_sent")
        self.history_sent = saved.get("history_sent")
        self._unsubs.append(async_track_utc_time_change(self.hass, self._async_sample, second=0))
        self._unsubs.append(
            async_track_utc_time_change(
                self.hass, self._async_slot, minute=list(range(0, 60, 5)), second=PUSH_OFFSET_SECONDS
            )
        )

    async def async_send_first(self) -> None:
        """Straight after set-up, send what the sensors say now, so the app shows something at once.

        Only when nothing has ever been sent: after a restart the five-minute slots carry on as before. The next
        push is the first slot at least five minutes later, and takes every minute in between.
        """
        if self.last_push_at or self.server_next_push_at or self.last_success_at:
            return
        self._async_sample(dt_util.utcnow())
        await self.async_push_if_due()

    async def async_stop(self) -> None:
        """Stop the timers and save the queue."""
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        self._cancel_retry()
        await self._store.async_save(self._data())

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Be told when the queue or push state changes (for the diagnostic sensors)."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @property
    def next_push_at(self) -> datetime | None:
        """The earliest time the next push may go."""
        times = [t for t in (self.last_push_at and self.last_push_at + PUSH_INTERVAL, self.server_next_push_at) if t]
        return max(times) if times else None

    def _data(self) -> dict[str, Any]:
        return {
            "queue": self.queue,
            "last_push_at": _format(self.last_push_at),
            "server_next_push_at": _format(self.server_next_push_at),
            "last_success_at": _format(self.last_success_at),
            "past_days_sent": self.past_days_sent,
            "history_sent": self.history_sent,
        }

    def _changed(self) -> None:
        self._store.async_delay_save(self._data, SAVE_DELAY)
        for listener in list(self._listeners):
            listener()

    @callback
    def _async_sample(self, now: datetime) -> None:
        """Take one reading of every sensor, stamped with the start of the minute."""
        when = now.replace(second=0, microsecond=0)

        def get(entity_id: str) -> tuple[str, str | None] | None:
            state = self.hass.states.get(entity_id)
            return (state.state, state.attributes.get("unit_of_measurement")) if state else None

        self.add_row(when, self.reader.read(get, when))

    def add_row(self, when: datetime, metrics: dict[str, float]) -> None:
        """Queue one minute's readings, and drop any the API would no longer keep."""
        if metrics:
            stamp = int(when.timestamp())
            if self.queue and self.queue[-1]["t"] >= stamp:
                # Never two rows for the same minute, and never out of order.
                return
            self.queue.append({"t": stamp, "m": metrics})
        cutoff = (dt_util.utcnow() - RETENTION + timedelta(hours=1)).timestamp()
        if self.queue and self.queue[0]["t"] < cutoff:
            self.queue = [row for row in self.queue if row["t"] >= cutoff]
        self._changed()

    async def _async_slot(self, now: datetime) -> None:
        await self.async_push_if_due()

    def _cancel_retry(self) -> None:
        if self._retry:
            self._retry()
            self._retry = None

    async def async_push_if_due(self) -> None:
        """Push one batch if there is anything to send and the API will take it now."""
        if self._pushing or self.auth_failed or not self.queue:
            return
        now = dt_util.utcnow()
        if self._wait_if_early(now):
            return
        self._cancel_retry()
        self._pushing = True
        try:
            await self._async_push(now)
        finally:
            self._pushing = False
            self._changed()
        if self.last_error == "rate_limited" and self.queue:
            self._wait_if_early(dt_util.utcnow())

    def _wait_if_early(self, now: datetime) -> bool:
        """True if it's too early to push. If the allowed time is close, push then."""
        allowed = self.next_push_at
        if not allowed or now >= allowed:
            return False
        if allowed - now <= WAIT_FOR_ALLOWED and not self._retry:
            self._retry = async_call_later(self.hass, allowed - now + WAIT_PADDING, self._async_retry)
        return True

    async def _async_retry(self, _now: datetime) -> None:
        self._retry = None
        await self.async_push_if_due()

    async def _async_push(self, now: datetime) -> None:
        samples, consumed = build_batch(self.queue, MAX_BATCH_SAMPLES)
        if not samples:
            del self.queue[:consumed]
            return
        # Past readings fill whatever room the live ones leave, so they never hold the live ones up.
        room = MAX_BATCH_SAMPLES - len(samples)
        older, older_consumed = build_batch(self.past_readings, room) if room >= MIN_ROOM else ([], 0)
        samples = older + samples
        local = dt_util.now()
        today = local.date().isoformat()
        # Once a day, and at the first push after installing or updating.
        past = self.past_days_sent is None or (self.past_days_sent != today and local.time() >= PAST_DAYS_FROM)
        energy = [] if self.energy_refused else await self.meter.async_read(past=past)
        system, complete = None, False
        if self.system_sent != today and not self.system_refused:
            system, complete = read_details(self.hass, self.entry.options)
        # Saved before sending, so a restart mid-push still waits five minutes.
        self.last_push_at = now
        await self._store.async_save(self._data())
        try:
            result = await self._async_send(samples, energy, system)
        except WattsRateLimited as error:
            # Nothing was stored: this push doesn't count, the API's time does.
            self.last_push_at = None
            self.server_next_push_at = error.next_push_at
            self.last_error = "rate_limited"
            _LOGGER.debug("Watts Occurrin’ asked to wait until %s", error.next_push_at)
            return
        except WattsAuthError:
            self.auth_failed = True
            self.last_error = "signed_out"
            _LOGGER.warning("Watts Occurrin’ signed this connection out; enter a new connection code to resume")
            self.entry.async_start_reauth(self.hass)
            return
        except WattsConnectionError as error:
            # It may have been stored. Keep the readings; resending duplicates is harmless.
            self.last_error = "offline"
            _LOGGER.info("Couldn't reach Watts Occurrin’ (%s); readings stay queued", error)
            return
        except WattsError as error:
            self.last_error = error.code
            if error.code == "not_linked":
                _LOGGER.warning("Watts Occurrin’ connection was unlinked; linking Home Assistant again")
                try:
                    await self.client.link()
                except WattsError as link_error:
                    self.last_error = link_error.code
                    _LOGGER.warning("Couldn't link Home Assistant to Watts Occurrin’: %s", link_error)
                return
            if error.code == "invalid_samples":
                # Retrying unchanged would fail forever and block everything queued behind it.
                _LOGGER.error("Watts Occurrin’ rejected %s readings as invalid; dropping them", len(samples))
                del self.queue[:consumed]
                del self.past_readings[:older_consumed]
                return
            _LOGGER.warning("Watts Occurrin’ push failed: %s", error)
            return
        del self.queue[:consumed]
        del self.past_readings[:older_consumed]
        await self._async_history(result.get("history"), now)
        if past and energy and not self.energy_refused:
            self.past_days_sent = today
        if complete:
            # Until every chosen sensor has answered, as after a restart, they go again with the next push.
            self.system_sent = today
        self.server_next_push_at = now + PUSH_INTERVAL
        self.last_success_at = now
        self.last_error = None
        _LOGGER.debug("Pushed %s readings to Watts Occurrin’: %s", len(samples), result)

    async def _async_history(self, asked: str | None, now: datetime) -> None:
        """When the API asks for past readings (once linked, or from its Admin page), read them from the recorder."""
        if asked and asked != self.history_sent and asked != self.history_asked:
            # Only up to now: from here the minute readings cover it.
            oldest_queued = self.queue[0]["t"] if self.queue else now.timestamp()
            end = dt_util.utc_from_timestamp(min(oldest_queued, now.timestamp()))
            rows = await async_past_rows(self.hass, self.reader.options, end)
            if rows is None:
                return
            self.past_readings, self.history_asked = rows, asked
        if self.history_asked and not self.past_readings:
            self.history_sent = self.history_asked

    async def _async_send(
        self, samples: list[dict[str, Any]], energy: list[dict[str, Any]], system: dict[str, Any] | None
    ) -> dict[str, Any]:
        """Push, leaving out an optional part the API refuses: nothing was stored, so the rest can go straight away."""
        while True:
            try:
                return await self.client.push(samples, energy, system)
            except WattsError as error:
                if error.code == "invalid_energy" and energy:
                    energy, self.energy_refused = [], True
                    refused = "the day's energy"
                elif error.code == "invalid_system" and system is not None:
                    system, self.system_refused = None, True
                    refused = "the system's details"
                else:
                    raise
            _LOGGER.warning("Watts Occurrin’ rejected %s; sending readings without it until the next start", refused)


def _parse(value: Any) -> datetime | None:
    return dt_util.parse_datetime(value) if isinstance(value, str) else None


def _format(value: datetime | None) -> str | None:
    return value.isoformat() if value else None
