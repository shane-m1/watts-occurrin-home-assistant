"""Conversion and batching rules, without Home Assistant."""

from datetime import UTC, datetime, timedelta

from custom_components.watts_occurrin.samples import EnergyRate, Reader, build_batch, iso

T0 = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)


def states(values):
    return lambda entity_id: values.get(entity_id)


def test_watts_and_kilowatts_become_kw_and_negatives_split():
    reader = Reader(
        {"solar": "sensor.pv", "grid_net": "sensor.grid", "battery_net": "sensor.batt", "battery_soc": "sensor.soc"}
    )
    row = reader.read(
        states(
            {
                "sensor.pv": ("3210", "W"),
                "sensor.grid": ("-1.2", "kW"),  # Home Assistant convention: negative is export
                "sensor.batt": ("-600", "W"),  # negative is charging
                "sensor.soc": ("63", "%"),
            }
        ),
        T0,
    )
    assert row == {
        "generationKw": 3.21,
        "exportKw": 1.2,
        "gridImportKw": 0.0,
        "batteryChargeKw": 0.6,
        "batteryDischargeKw": 0.0,
        "batteryPercent": 63.0,
        # 3.21 solar - 1.2 export - 0.6 charging
        "homeLoadKw": 1.41,
    }


def test_inverted_sensors_and_separate_sensors():
    inverted = Reader(
        {
            "solar": "sensor.pv",
            "grid_net": "sensor.grid",
            "grid_net_export_positive": True,
            "battery_net": "sensor.batt",
            "battery_net_charge_positive": True,
        }
    )
    row = inverted.read(
        states({"sensor.pv": ("0", "kW"), "sensor.grid": ("0.5", "kW"), "sensor.batt": ("0.25", "kW")}), T0
    )
    assert row["exportKw"] == 0.5 and row["gridImportKw"] == 0
    assert row["batteryChargeKw"] == 0.25 and row["batteryDischargeKw"] == 0

    separate = Reader(
        {"solar": "sensor.pv", "home": "sensor.load", "grid_import": "sensor.imp", "grid_export": "sensor.exp"}
    )
    row = separate.read(
        states(
            {
                "sensor.pv": ("-0.004", "kW"),
                "sensor.load": ("450", "W"),
                "sensor.imp": ("450", "W"),
                "sensor.exp": ("0", "W"),
            }
        ),
        T0,
    )
    assert row == {"generationKw": 0.0, "homeLoadKw": 0.45, "gridImportKw": 0.45, "exportKw": 0.0}


def test_unavailable_or_unknown_units_are_left_out_not_zero():
    reader = Reader({"solar": "sensor.pv", "grid_net": "sensor.grid", "battery_soc": "sensor.soc"})
    row = reader.read(
        states({"sensor.pv": ("unavailable", "W"), "sensor.grid": ("12", "A"), "sensor.soc": ("140", "%")}), T0
    )
    assert row == {}
    assert Reader({"solar": "sensor.pv"}).read(states({}), T0) == {}


def test_energy_counters_become_average_power():
    rate = EnergyRate()
    assert rate.update(0, 10.0) is None
    assert rate.update(30, 10.0) is None  # too short a span to say
    assert abs(rate.update(60, 10.05) - 3.0) < 1e-9  # 0.05 kWh in a minute
    assert abs(rate.update(120, 10.10) - 3.0) < 1e-9
    assert rate.update(180, 0.0) is None  # counter reset at midnight starts again

    reader = Reader({"solar": "sensor.pv_energy"})
    assert reader.read(states({"sensor.pv_energy": ("1000", "Wh")}), T0) == {}
    row = reader.read(states({"sensor.pv_energy": ("1.06", "kWh")}), T0 + timedelta(minutes=1))
    assert row == {"generationKw": 3.6}


def rows(minutes, start=T0):
    return [
        {
            "t": int((start + timedelta(minutes=i)).timestamp()),
            "m": {"generationKw": i / 10, "exportKw": 0.1, "homeLoadKw": 0.5, "batteryPercent": 50 + i % 3},
        }
        for i in range(minutes)
    ]


def test_a_finished_slot_is_averaged_and_the_newest_reading_is_sent_as_it_is():
    samples, consumed = build_batch(rows(6))
    assert consumed == 6
    assert samples == [
        {"metric": "generationKw", "value": 0.2, "at": "2026-12-19T12:04:00Z"},
        {"metric": "exportKw", "value": 0.1, "at": "2026-12-19T12:04:00Z"},
        {"metric": "homeLoadKw", "value": 0.5, "at": "2026-12-19T12:04:00Z"},
        {"metric": "batteryPercent", "value": 51, "at": "2026-12-19T12:04:00Z"},
        {"metric": "generationKw", "value": 0.5, "at": "2026-12-19T12:05:00Z"},
        {"metric": "exportKw", "value": 0.1, "at": "2026-12-19T12:05:00Z"},
        {"metric": "homeLoadKw", "value": 0.5, "at": "2026-12-19T12:05:00Z"},
        {"metric": "batteryPercent", "value": 52, "at": "2026-12-19T12:05:00Z"},
    ]


def test_backlog_is_sent_oldest_first_in_pushes_of_at_most_500():
    queue = rows(3 * 24 * 60)  # three days offline
    pushes = []
    while queue:
        samples, consumed = build_batch(queue)
        assert 0 < len(samples) <= 500
        pushes.append(samples)
        del queue[:consumed]
    # Four metrics in each of 864 five-minute slots; home use and the battery are history too.
    history = [s for p in pushes for s in p]
    assert len(history) == 4 * 3 * 24 * 12
    assert [s["at"] for s in history] == sorted(s["at"] for s in history)
    assert len(pushes) == 7
    assert pushes[0][0]["at"] == "2026-12-19T12:04:00Z"


def test_iso():
    assert iso(int(T0.timestamp())) == "2026-12-19T12:00:00Z"


def test_each_strings_power_is_sent_in_the_apps_order():
    reader = Reader({"solar": "sensor.solar", "pv1": "sensor.east", "pv2": "sensor.west", "pv3": "sensor.gone"})
    states = {"sensor.solar": ("2000", "W"), "sensor.east": ("1.25", "kW"), "sensor.west": ("-3", "W")}
    assert reader.read(states.get, T0) == {"generationKw": 2.0, "pv1Kw": 1.25, "pv2Kw": 0.0}
    assert {"sensor.east", "sensor.west"} <= set(reader.entity_ids)
