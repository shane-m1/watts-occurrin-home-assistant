"""Sampling every minute and pushing at most once every five minutes, on a real Home Assistant core."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.watts_occurrin.const import DEFAULT_API_URL, DOMAIN

from .conftest import OWNER, TOKEN

START = datetime(2026, 12, 19, 12, 0, 30, tzinfo=UTC)
ENTRY_ID = "test1"
OPTIONS = {"solar": "sensor.pv_power", "grid_net": "sensor.grid_power", "battery_soc": "sensor.bat_soc"}


@pytest.fixture
async def entry(hass: HomeAssistant, watts, freezer: FrozenDateTimeFactory, hass_storage) -> MockConfigEntry:
    """An installation that has uploaded before, so the five-minute slots just carry on."""
    hass_storage[f"{DOMAIN}.{ENTRY_ID}"] = {"version": 1, "data": {"last_success_at": "2026-12-19T11:00:10+00:00"}}
    return await set_up(hass, freezer, START)


async def set_up(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, when: datetime, options: dict[str, str] = OPTIONS
) -> MockConfigEntry:
    freezer.move_to(when)
    hass.states.async_set("sensor.pv_power", "3210", {"unit_of_measurement": "W"})
    hass.states.async_set("sensor.grid_power", "-1500", {"unit_of_measurement": "W"})
    hass.states.async_set("sensor.bat_soc", "63", {"unit_of_measurement": "%"})
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=ENTRY_ID,
        unique_id=OWNER,
        title="Sunny Side",
        options=options,
        data={"api_url": DEFAULT_API_URL, "session_token": TOKEN, "owner_id": OWNER},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry


async def run_minutes(hass: HomeAssistant, freezer: FrozenDateTimeFactory, minutes: int) -> None:
    """Move the clock forward second-accurately through each timer, as a running Home Assistant would."""
    now = datetime.now(UTC)
    for _ in range(minutes * 6):
        now += timedelta(seconds=10)
        freezer.move_to(now)
        async_fire_time_changed(hass, now)
        await hass.async_block_till_done()


def assert_spaced(times: list[datetime]) -> None:
    for earlier, later in zip(times, times[1:], strict=False):
        assert later - earlier >= timedelta(minutes=5), f"pushes at {earlier} and {later}"


async def test_links_samples_every_minute_and_pushes_on_five_minute_slots(
    hass: HomeAssistant, entry, watts, freezer
) -> None:
    assert entry.state is ConfigEntryState.LOADED
    assert watts.connection["vendor"] == "homeassistant"

    await run_minutes(hass, freezer, 31)
    times = [at for at, _ in watts.pushes]
    assert times == [datetime(2026, 12, 19, 12, m, 10, tzinfo=UTC) for m in (5, 10, 15, 20, 25, 30)]
    assert watts.refused == []

    # The first push covers 12:01 to 12:05; one value per metric for the slot that ended, plus the 12:05 reading.
    first = watts.pushes[0][1]
    assert {s["metric"] for s in first} == {"generationKw", "exportKw", "gridImportKw", "homeLoadKw", "batteryPercent"}
    assert {"metric": "generationKw", "value": 3.21, "at": "2026-12-19T12:04:00Z"} in first
    assert {"metric": "exportKw", "value": 1.5, "at": "2026-12-19T12:05:00Z"} in first
    # Nothing left queued but the minutes since the last push.
    assert len(entry.runtime_data.queue) <= 1

    assert hass.states.get("sensor.watts_occurrin_upload_status").state == "ok"
    assert hass.states.get("sensor.watts_occurrin_last_upload").state == "2026-12-19T12:30:10+00:00"


async def test_outage_is_backfilled_oldest_first_without_losing_readings(
    hass: HomeAssistant, entry, watts, freezer
) -> None:
    watts.offline = True
    await run_minutes(hass, freezer, 3 * 60)
    assert watts.pushes == []
    queued = len(entry.runtime_data.queue)
    assert queued >= 179
    assert hass.states.get("sensor.watts_occurrin_upload_status").state == "offline"
    assert int(hass.states.get("sensor.watts_occurrin_minutes_waiting_to_upload").state) == queued

    watts.offline = False
    await run_minutes(hass, freezer, 30)
    assert_spaced([at for at, _ in watts.pushes])
    history = [s["at"] for _, samples in watts.pushes for s in samples if s["metric"] == "generationKw"]
    assert history == sorted(history), "oldest first"
    # One generation value for every five-minute slot from 12:00 onwards, none skipped.
    slots = sorted({(datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp() // 300) for at in history})
    assert slots == list(range(int(slots[0]), int(slots[-1]) + 1))
    assert slots[0] == START.timestamp() // 300
    assert len(entry.runtime_data.queue) <= 1


async def test_a_429_waits_for_next_push_at(hass: HomeAssistant, entry, watts, freezer) -> None:
    # Another client pushed for this account at 12:03:00, so the API refuses until 12:08:00.
    watts.last_push_at = datetime(2026, 12, 19, 12, 3, tzinfo=UTC)
    await run_minutes(hass, freezer, 16)
    assert watts.refused == [datetime(2026, 12, 19, 12, 5, 10, tzinfo=UTC)]
    # The next slot after nextPushAt, then every slot.
    assert [at for at, _ in watts.pushes] == [datetime(2026, 12, 19, 12, m, 10, tzinfo=UTC) for m in (10, 15)]


async def test_a_429_from_network_jitter_retries_just_after_next_push_at(
    hass: HomeAssistant, entry, watts, freezer
) -> None:
    # The last push arrived half a second late, so a push exactly on the slot is a moment early.
    watts.last_push_at = datetime(2026, 12, 19, 12, 0, 10, 500000, tzinfo=UTC)
    await run_minutes(hass, freezer, 6)
    assert watts.refused == [datetime(2026, 12, 19, 12, 5, 10, tzinfo=UTC)]
    assert len(watts.pushes) == 1
    assert (
        timedelta(seconds=0.5)
        <= watts.pushes[0][0] - datetime(2026, 12, 19, 12, 5, 10, tzinfo=UTC)
        <= timedelta(seconds=15)
    )


async def test_a_server_error_counts_as_a_push_and_keeps_the_readings(
    hass: HomeAssistant, entry, watts, freezer
) -> None:
    watts.server_error = True
    await run_minutes(hass, freezer, 6)
    assert watts.pushes == [] and watts.refused == []
    watts.server_error = False
    await run_minutes(hass, freezer, 5)
    assert [at for at, _ in watts.pushes] == [datetime(2026, 12, 19, 12, 10, 10, tzinfo=UTC)]
    assert watts.refused == [], "never retried inside five minutes of a push the API may have stored"
    sent = {s["at"] for s in watts.pushes[0][1] if s["metric"] == "generationKw"}
    assert sent == {"2026-12-19T12:04:00Z", "2026-12-19T12:09:00Z", "2026-12-19T12:10:00Z"}


async def test_restart_keeps_the_queue_and_the_five_minute_gap(hass: HomeAssistant, entry, watts, freezer) -> None:
    await run_minutes(hass, freezer, 5)  # pushed at 12:05:10
    assert len(watts.pushes) == 1
    await run_minutes(hass, freezer, 2)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert len(entry.runtime_data.queue) >= 1, "readings queued before the restart are kept"
    await run_minutes(hass, freezer, 4)
    assert_spaced([at for at, _ in watts.pushes])
    assert len(watts.pushes) == 2 and watts.refused == []


async def test_signed_out_stops_pushing_and_asks_for_a_new_code(hass: HomeAssistant, entry, watts, freezer) -> None:
    watts.token_valid = False
    await run_minutes(hass, freezer, 11)
    assert watts.pushes == []
    assert hass.states.get("sensor.watts_occurrin_upload_status").state == "signed_out"
    flows = hass.config_entries.flow.async_progress()
    assert [f["context"]["source"] for f in flows] == ["reauth"]


async def test_removing_the_integration_signs_out(hass: HomeAssistant, entry, watts) -> None:
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert watts.signed_out


async def test_setup_explains_an_account_linked_to_fox(hass: HomeAssistant, watts, freezer) -> None:
    watts.connection = {"vendor": "foxess", "serial": "TEST-1", "kind": "poll"}
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=OWNER,
        options=OPTIONS,
        data={"api_url": DEFAULT_API_URL, "session_token": TOKEN, "owner_id": OWNER},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert "Disconnect it under My system" in entry.reason


async def test_the_first_readings_go_straight_after_set_up(hass: HomeAssistant, watts, freezer) -> None:
    now = datetime(2026, 12, 19, 12, 2, 30, tzinfo=UTC)
    entry = await set_up(hass, freezer, now)
    assert [at for at, _ in watts.pushes] == [now]
    assert {"metric": "generationKw", "value": 3.21, "at": "2026-12-19T12:02:00Z"} in watts.pushes[0][1]
    assert hass.states.get("sensor.watts_occurrin_upload_status").state == "ok"

    # 12:05 is too soon, so it waits for 12:10 without asking, and nothing in between is lost.
    await run_minutes(hass, freezer, 14)
    assert [at for at, _ in watts.pushes[1:]] == [datetime(2026, 12, 19, 12, m, 10, tzinfo=UTC) for m in (10, 15)]
    assert watts.refused == []
    sent = {s["at"][11:16] for _, samples in watts.pushes for s in samples if s["metric"] == "generationKw"}
    assert {"12:04", "12:09", "12:14"} <= sent

    # Not again after a restart.
    pushes = len(watts.pushes)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(watts.pushes) == pushes


async def test_a_refused_first_push_goes_at_the_next_allowed_slot(hass: HomeAssistant, watts, freezer) -> None:
    watts.last_push_at = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    await set_up(hass, freezer, datetime(2026, 12, 19, 12, 2, 30, tzinfo=UTC))
    assert watts.pushes == [] and len(watts.refused) == 1
    await run_minutes(hass, freezer, 4)
    assert [at for at, _ in watts.pushes] == [datetime(2026, 12, 19, 12, 5, 10, tzinfo=UTC)]
