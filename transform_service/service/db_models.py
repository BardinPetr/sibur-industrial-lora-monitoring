"""SQLAlchemy ORM for the seven entities in the database diagram."""
from datetime import datetime
from enum import Enum

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum as SqlEnum,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


SCHEMA = "telemetry"


class Base(DeclarativeBase):
    pass


class LocationKind(str, Enum):
    enterprise = "enterprise"
    plant = "plant"
    workshop = "workshop"
    room = "room"
    cabinet = "cabinet"


class DataKind(str, Enum):
    double = "double"
    boolean = "boolean"


class RawKind(str, Enum):
    int16 = "int16"
    uint16 = "uint16"
    uint32 = "uint32"


def _enum(enum_class, name):
    return SqlEnum(
        enum_class,
        name=name,
        schema=SCHEMA,
        values_callable=lambda members: [member.value for member in members],
    )


class Location(Base):
    __tablename__ = "location"
    __table_args__ = (
        Index("location_sibling_code", text("COALESCE(parent_id, 0)"), text("lower(code)"), unique=True),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey(f"{SCHEMA}.location.id"))
    code: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    location_type: Mapped[LocationKind] = mapped_column("type", _enum(LocationKind, "location_kind"))
    description: Mapped[str | None] = mapped_column(Text)


class Unit(Base):
    __tablename__ = "unit"
    __table_args__ = {"schema": SCHEMA}

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    code: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)


class Parameter(Base):
    __tablename__ = "parameter"
    __table_args__ = (CheckConstraint("version > 0"), {"schema": SCHEMA})

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey(f"{SCHEMA}.parameter.id"))
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    code: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    data_type: Mapped[DataKind] = mapped_column(_enum(DataKind, "data_kind"), nullable=False)
    unit_id: Mapped[int | None] = mapped_column(ForeignKey(f"{SCHEMA}.unit.id"))
    multiplier: Mapped[float] = mapped_column(Float, nullable=False)
    raw_data_type: Mapped[RawKind] = mapped_column(_enum(RawKind, "raw_kind"), nullable=False)
    transform_config: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Template(Base):
    __tablename__ = "template"
    __table_args__ = (CheckConstraint("version > 0"), {"schema": SCHEMA})

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey(f"{SCHEMA}.template.id"))
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    code: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Slot(Base):
    __tablename__ = "slot"
    __table_args__ = (
        UniqueConstraint("template_id", "slot_number"),
        CheckConstraint("slot_number >= 0"),
        CheckConstraint("modbus_offset >= 0"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    template_id: Mapped[int] = mapped_column(ForeignKey(f"{SCHEMA}.template.id"), nullable=False)
    parameter_id: Mapped[int] = mapped_column(ForeignKey(f"{SCHEMA}.parameter.id"), nullable=False)
    slot_number: Mapped[int] = mapped_column(Integer, nullable=False)
    modbus_offset: Mapped[int] = mapped_column(Integer, nullable=False)


class Instance(Base):
    __tablename__ = "instance"
    __table_args__ = (
        CheckConstraint("modbus_base_address BETWEEN 0 AND 65535"),
        CheckConstraint("valid_to IS NULL OR valid_from < valid_to"),
        Index("instance_location_template_period", "location_id", "template_id", "valid_from"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    location_id: Mapped[int] = mapped_column(ForeignKey(f"{SCHEMA}.location.id"), nullable=False)
    template_id: Mapped[int] = mapped_column(ForeignKey(f"{SCHEMA}.template.id"), nullable=False)
    modbus_base_address: Mapped[int] = mapped_column(Integer, nullable=False)
    # seed-demo uses PostgreSQL -infinity. Filter in SQL, don't ask psycopg to
    # turn that sentinel into a Python datetime when loading a route.
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, deferred=True)
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DeviceSetting(Base):
    __tablename__ = "device_setting"
    __table_args__ = (
        CheckConstraint("setting_number >= 0"),
        CheckConstraint("register_count BETWEEN 1 AND 125"),
        CheckConstraint("word_order IN ('high_first', 'low_first')"),
        CheckConstraint("valid_to IS NULL OR valid_from < valid_to"),
        Index(
            "device_setting_eui_setting_period",
            "device_eui",
            "setting_number",
            "valid_from",
            unique=True,
            postgresql_where=text("device_eui IS NOT NULL"),
        ),
        Index(
            "device_setting_eui_setting_current",
            "device_eui",
            "setting_number",
            unique=True,
            postgresql_where=text("device_eui IS NOT NULL AND valid_to IS NULL"),
        ),
        Index(
            "device_setting_name_poll_period",
            "device_name",
            "poll_id",
            "valid_from",
            unique=True,
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    device_eui: Mapped[str | None] = mapped_column(Text)
    device_name: Mapped[str] = mapped_column(Text, nullable=False)
    setting_number: Mapped[int] = mapped_column(Integer, nullable=False)
    poll_id: Mapped[str] = mapped_column(Text, nullable=False)
    block_code: Mapped[str] = mapped_column(Text, nullable=False)
    instance_id: Mapped[int] = mapped_column(ForeignKey(f"{SCHEMA}.instance.id"), nullable=False)
    register_count: Mapped[int] = mapped_column(Integer, nullable=False)
    word_order: Mapped[str] = mapped_column(Text, nullable=False)
    map_name: Mapped[str] = mapped_column(Text, nullable=False)
    map_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    # seed-demo uses PostgreSQL -infinity. Filter in SQL, don't ask psycopg to
    # turn that sentinel into a Python datetime when loading a route.
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, deferred=True)
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Measurement(Base):
    __tablename__ = "measurement"
    __table_args__ = (
        Index("measurement_instance_time", "instance_id", "measured_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    instance_id: Mapped[int] = mapped_column(ForeignKey(f"{SCHEMA}.instance.id"), nullable=False)
    slot_number: Mapped[int] = mapped_column(Integer, nullable=False)
    value: Mapped[float] = mapped_column(Float, nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    measured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
