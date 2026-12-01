from datetime import datetime

from sqlalchemy import Boolean, Integer, Text, DateTime
from sqlalchemy.orm import Mapped, mapped_column

from . import Base


class Profile(Base):
    __tablename__ = "profiles"

    profile_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    profile_name: Mapped[str] = mapped_column(Text, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default="now()")
