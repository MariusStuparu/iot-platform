def test_imports_config():
    from src.config import settings
    assert settings.postgres_db == "iot_sensors"
