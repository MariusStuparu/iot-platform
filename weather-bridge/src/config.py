from pydantic_settings import BaseSettings
import os


class Settings(BaseSettings):
    mqtt_broker: str = os.getenv("MQTT_BROKER", "mosquitto")
    mqtt_port: int = int(os.getenv("MQTT_PORT", 1883))
    z2m_topic: str = "zigbee2mqtt/ws90_weather_station"
    http_port: int = int(os.getenv("HTTP_PORT", 8090))


settings = Settings()
