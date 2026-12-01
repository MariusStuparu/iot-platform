from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


# Import all models so they register with Base.metadata
from .device import Device  # noqa: E402, F401
from .reading import SensorReading  # noqa: E402, F401
from .fact import Fact  # noqa: E402, F401
from .profile import Profile  # noqa: E402, F401
# SensorHourly uses a separate base — it's a read-only view, not managed by Alembic
