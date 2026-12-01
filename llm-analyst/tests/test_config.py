from src.config import settings


def test_claude_defaults_are_safe():
    assert settings.claude_enabled is False          # opt-in by default
    assert settings.claude_model == "claude-haiku-4-5"
    assert settings.claude_daily_request_cap == 50
    assert settings.claude_rpm == 5
    assert settings.claude_itpm == 10_000
    assert settings.claude_otpm == 4_000
    assert settings.claude_queue_maxsize == 64


def test_schedule_defaults_are_scattered():
    assert settings.digest_hour_utc == 4
    assert settings.thermal_hour_utc == 5
    assert settings.battery_hour_utc == 6
    assert settings.anomaly_minute_offset == 15
