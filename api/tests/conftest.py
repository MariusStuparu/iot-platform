import os
import sys

# app.config reads these at import time; app.database builds an engine from
# database_url. create_async_engine is lazy, so a dummy DSN is enough to import
# the routers without a live database.
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")
os.environ.setdefault("MQTT_BROKER", "localhost")
os.environ.setdefault("MQTT_PORT", "1883")
os.environ.setdefault("FACT_ENGINE_INTERVAL", "30")
os.environ.setdefault("RULES_FILE", "app/rules.yml")

# Make `import app.<module>` work — app is the package uvicorn serves.
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
