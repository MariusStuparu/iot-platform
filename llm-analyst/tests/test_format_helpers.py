from src.analysis import _format_anomaly_temperatures, _format_batteries, _format_temperatures
from src.db import BatteryStatus, ExteriorReading, RoomTemperature


def test_format_temperatures_handles_none_aggregates():
    # A SQL AVG/MIN/MAX can return NULL -> None; formatting must not crash.
    room = RoomTemperature(
        room_name="Bucatarie", device_name="t1", device_id=1,
        avg_value=None, min_value=None, max_value=None, sample_count=0,
    )
    ext = ExteriorReading(
        device_name="WS90", device_type="weather",
        avg_value=None, min_value=1.2, max_value=3.4,
    )
    out = _format_temperatures([room], [ext])  # must not raise
    assert "n/a" in out
    assert "Bucatarie" in out
    assert "3.4" in out  # non-None values still formatted


def test_format_temperatures_formats_normal_values():
    room = RoomTemperature(
        room_name="Hol", device_name="t2", device_id=2,
        avg_value=21.25, min_value=20.0, max_value=22.5, sample_count=10,
    )
    out = _format_temperatures([room], [])
    assert "21.2" in out and "20.0" in out and "22.5" in out


def test_format_batteries_handles_none_level():
    b = BatteryStatus(
        device_name="sensor", device_id=3, room_name="Hol",
        avg_level=None, daily_drain=None, days_remaining=None,
    )
    out = _format_batteries([b])  # must not raise
    assert "n/a" in out


def _room(name: str, avg: float) -> RoomTemperature:
    return RoomTemperature(
        room_name=name, device_name=f"TEMP {name}", device_id=hash(name) % 1000,
        avg_value=avg, min_value=avg - 0.1, max_value=avg + 0.1, sample_count=4,
    )


def test_anomaly_temperatures_collapse_normal_indoor_spread():
    # 2026-10-04 05:24 input: kitchen 23.4 vs children 22.3 is a 1.1°C spread — normal.
    # Listing rooms side by side baits the 4B model into "significantly warmer".
    rooms = [_room("Bucatarie", 23.4), _room("Dormitor Copii", 22.3), _room("Sufragerie", 22.6)]
    out = _format_anomaly_temperatures(rooms, [])
    assert "Bucatarie" not in out and "Dormitor Copii" not in out and "Sufragerie" not in out
    assert "22.3" in out and "23.4" in out  # the range is still stated
    assert "normal" in out


def test_anomaly_temperatures_list_only_outliers():
    rooms = [
        _room("Bucatarie", 23.4), _room("Dormitor Copii", 22.3),
        _room("Sufragerie", 22.6), _room("Balcon", 15.5),
    ]
    out = _format_anomaly_temperatures(rooms, [])
    assert "Balcon" in out and "15.5" in out
    assert "Bucatarie" not in out


def test_anomaly_temperatures_keep_semi_outdoor_rooms_out_of_the_indoor_median():
    # 2026-11-05 04:50 insight: a vented balcony at 19.0°C was flagged against indoor rooms.
    rooms = [
        _room("Bucatarie", 23.4), _room("Dormitor Copii", 22.3),
        _room("Sufragerie", 22.6), _room("Balcon", 19.0),
    ]
    out = _format_anomaly_temperatures(rooms, [], frozenset({"Balcon"}))
    indoor, _, rest = out.partition("Semi-outdoor")
    assert "Balcon" not in indoor and "indoor median" not in out
    assert "3 rooms between 22.3°C and 23.4°C" in indoor
    assert "Balcon" in rest and "19.0" in rest and "not an anomaly" in rest
    assert rest.index("Balcon") < rest.index("Exterior / Weather")


def test_anomaly_temperatures_semi_outdoor_room_does_not_shift_the_median():
    # A cold balcony must not drag the median down and turn a warm indoor room into an outlier.
    rooms = [_room("Bucatarie", 24.5), _room("Sufragerie", 22.6), _room("Balcon", 10.0)]
    out = _format_anomaly_temperatures(rooms, [], frozenset({"Balcon"}))
    assert "Bucatarie" not in out and "2 rooms between 22.6°C and 24.5°C" in out


def test_format_temperatures_labels_semi_outdoor_room():
    room = _room("Balcon", 19.0)
    assert "Indoor" not in _format_temperatures([room], [], semi_outdoor=True)
    assert "Semi-outdoor" in _format_temperatures([room], [], semi_outdoor=True)
    assert "Indoor" in _format_temperatures([room], [])


def test_anomaly_temperatures_skip_rooms_without_average():
    rooms = [_room("Bucatarie", 23.4), RoomTemperature(
        room_name="Hol", device_name="t", device_id=9,
        avg_value=None, min_value=None, max_value=None, sample_count=0,
    )]
    out = _format_anomaly_temperatures(rooms, [])  # must not raise
    assert "Hol" not in out


def test_format_batteries_copies_the_forecast_date():
    from datetime import date

    b = BatteryStatus(
        device_name="MOTION kitchen", device_id=47, room_name="Bucatarie",
        avg_level=35.0, daily_drain=1.06, days_remaining=23.4, replace_by=date(2026, 10, 27),
    )
    out = _format_batteries([b])
    assert "replace by 2026-10-27" in out and "~23 days remaining" in out
    assert "1.06%/day" in out
