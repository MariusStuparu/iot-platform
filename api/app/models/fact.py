from datetime import datetime

from sqlalchemy import Column, BigInteger, Integer, Text, DateTime, ForeignKey, text
from sqlalchemy.dialects.postgresql import JSONB

from . import Base


class Fact(Base):
    __tablename__ = "facts"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    time = Column(DateTime(timezone=True), primary_key=True, nullable=False)
    device_id = Column(Integer, ForeignKey("devices.device_id"), nullable=True)
    fact_type = Column(Text, nullable=False)
    description = Column(Text, nullable=True)
    metadata_ = Column("metadata", JSONB, server_default=text("'{}'::jsonb"))
