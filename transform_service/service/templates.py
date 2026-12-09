"""Resolve register polls and persist measurements with SQLAlchemy ORM."""
from pathlib import Path

from sqlalchemy import DateTime, String, cast, create_engine, func, inspect, literal, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from .db_models import (
    Base,
    DataKind,
    Instance,
    Location,
    LocationKind,
    Measurement,
    Parameter,
    RawKind,
    Slot,
    Template,
    Unit,
)
from .fixtures import ASSETS, BINDINGS, LAYOUTS, ROUTES, SEMANTICS, TEMPLATES, UNITS, make_poll
from .model import Parameter as ResolvedParameter
from .model import Poll


EXPECTED_TABLES = {
    "instance",
    "location",
    "measurement",
    "parameter",
    "slot",
    "template",
    "unit",
}


class TemplateUnavailable(ValueError):
    pass


class FixtureTemplates:
    def __init__(self):
        self.routes = {(device, poll): make_poll(asset, block)
                       for device, poll, asset, block in ROUTES}

    def resolve(self, device_id, poll_id, observed_at=None):
        result = self.routes.get((device_id, poll_id))
        if result is None:
            raise TemplateUnavailable("Unknown device and poll")
        return result


class PostgresTemplates:
    def __init__(self, dsn):
        if not dsn:
            raise ValueError("DATABASE_URL is required for postgres mode")
        self.dsn = dsn
        self.engine = create_engine(
            make_url(dsn).set(drivername="postgresql+psycopg"),
            connect_args={
                "connect_timeout": 3,
                "options": "-c search_path=telemetry,pg_catalog -c statement_timeout=10000",
            },
            pool_pre_ping=True,
        )
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)

    def resolve(self, device_id, poll_id, observed_at):
        route = next(
            (item for item in ROUTES if item[0] == device_id and item[1] == poll_id),
            None,
        )
        if route is None:
            raise TemplateUnavailable("Unknown device and poll")
        _, _, asset_code, block_code = route
        layout_code, _, word_order = BINDINGS[asset_code]
        block_start, count, _ = LAYOUTS[layout_code][block_code]
        timestamp = cast(
            literal(observed_at, type_=String()),
            DateTime(timezone=True),
        )
        statement = (
            select(
                Location.code,
                Template.version,
                Instance.id,
                Instance.modbus_base_address,
                Slot.slot_number,
                Slot.modbus_offset,
                Parameter.code,
                Parameter.version,
                Parameter.data_type,
                Unit.code,
                Parameter.multiplier,
                Parameter.raw_data_type,
                Parameter.transform_config,
            )
            .join(Instance, Instance.location_id == Location.id)
            .join(Template, Template.id == Instance.template_id)
            .join(Slot, Slot.template_id == Template.id)
            .join(Parameter, Parameter.id == Slot.parameter_id)
            .outerjoin(Unit, Unit.id == Parameter.unit_id)
            .where(
                Location.code == asset_code,
                Template.code == block_code,
                Instance.valid_from <= timestamp,
                (Instance.valid_to.is_(None)) | (Instance.valid_to > timestamp),
            )
            .order_by(Slot.slot_number)
        )
        with self.sessions() as session:
            rows = session.execute(statement).all()
        if not rows:
            raise TemplateUnavailable("Unknown device, poll or instance at measurement time")
        if len({row[2] for row in rows}) != 1:
            raise TemplateUnavailable("Multiple active instances match this poll")

        base_register = rows[0][3]
        parameters = []
        for row in rows:
            config = row[12]
            parameters.append(
                ResolvedParameter(
                    output_key=config["output_key"],
                    code=row[6],
                    template_code=config["template_code"],
                    version=row[7],
                    offset=row[5],
                    word_count=2 if row[11] == RawKind.uint32 else 1,
                    data_type=row[8].value,
                    unit=row[9],
                    multiplier=str(row[10]),
                    library_version=int(config["library_version"]),
                    source=config["source"],
                    instance_id=row[2],
                    slot_number=row[4],
                )
            )
        return Poll(
            asset_code,
            layout_code,
            rows[0][1],
            block_code,
            base_register + block_start,
            count,
            word_order,
            tuple(parameters),
        )

    def record(self, result, route, received_at):
        if any(parameter.instance_id is None or parameter.slot_number is None
               for parameter in route.parameters):
            raise RuntimeError("Database poll parameter is missing its instance or slot id")
        with self.sessions.begin() as session:
            session.add_all(
                Measurement(
                    instance_id=parameter.instance_id,
                    slot_number=parameter.slot_number,
                    value=float(result["data"][parameter.output_key]),
                    received_at=received_at,
                    measured_at=result["observed_at"],
                )
                for parameter in route.parameters
            )
        return result


def _validate_schema(engine):
    with engine.connect() as connection:
        inspector = inspect(connection)
        tables = set(inspector.get_table_names(schema="telemetry"))
        if tables != EXPECTED_TABLES:
            raise RuntimeError(
                "The telemetry schema must contain exactly the seven tables from the diagram; "
                f"found {sorted(tables)}"
            )
        actual_columns = {
            table: {column["name"] for column in inspector.get_columns(table, schema="telemetry")}
            for table in tables
        }
        expected_columns = {
            table.name: {column.name for column in table.columns}
            for table in Base.metadata.tables.values()
        }
        if actual_columns != expected_columns:
            raise RuntimeError("The telemetry table columns do not match the database diagram")


def seed_demo(dsn):
    repo = PostgresTemplates(dsn)
    schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
    with repo.engine.begin() as connection:
        connection.exec_driver_sql(schema)
    _validate_schema(repo.engine)

    with repo.sessions.begin() as session:
        if session.scalar(select(func.count()).select_from(Template)):
            return

        locations = {}
        for code, name, kind, parent in ASSETS:
            location = Location(
                code=code,
                name=name,
                location_type=LocationKind(kind),
                parent_id=locations[parent].id if parent else None,
            )
            session.add(location)
            session.flush()
            locations[code] = location

        units = {code: Unit(code=code, name=name) for code, name in UNITS.items()}
        session.add_all(units.values())
        session.flush()

        template_by_block = {}
        block_specs = []
        for layout_code, block_map in LAYOUTS.items():
            for block_code, (block_start, _, fields) in block_map.items():
                template = Template(
                    parent_id=None,
                    version=1,
                    code=block_code,
                    name=f"{layout_code}: {block_code}",
                )
                session.add(template)
                template_by_block[block_code] = template
                block_specs.append((layout_code, block_code, block_start, fields))

        session.flush()
        parameter_slots = []
        for layout_code, block_code, block_start, fields in block_specs:
            template = template_by_block[block_code]
            for slot_number, (output_key, template_code, offset) in enumerate(
                sorted(fields, key=lambda field: field[0])
            ):
                parameter_code, multiplier, width, source = TEMPLATES[template_code]
                data_type, unit_code = SEMANTICS[parameter_code]
                raw_kind = (
                    RawKind.uint32
                    if width == 2
                    else RawKind.int16 if parameter_code == "temperature" else RawKind.uint16
                )
                parameter = Parameter(
                    parent_id=None,
                    version=1,
                    code=parameter_code,
                    name=parameter_code,
                    data_type=DataKind(data_type),
                    unit_id=units[unit_code].id if unit_code else None,
                    multiplier=float(multiplier),
                    raw_data_type=raw_kind,
                    transform_config={
                        "source": source,
                        "library_version": 1,
                        "template_code": template_code,
                        "output_key": output_key,
                    },
                )
                session.add(parameter)
                parameter_slots.append((template, parameter, slot_number, offset - block_start))

        session.flush()
        session.add_all(
            Slot(
                template_id=template.id,
                parameter_id=parameter.id,
                slot_number=slot_number,
                modbus_offset=modbus_offset,
            )
            for template, parameter, slot_number, modbus_offset in parameter_slots
        )
        session.flush()

        instances = []
        for layout_code, block_code, block_start, _ in block_specs:
            for asset_code, (bound_layout, base, _) in BINDINGS.items():
                if bound_layout != layout_code:
                    continue
                instances.append(
                    Instance(
                        location_id=locations[asset_code].id,
                        template_id=template_by_block[block_code].id,
                        modbus_base_address=base,
                        valid_from=cast(
                            literal("-infinity", type_=String()),
                            DateTime(timezone=True),
                        ),
                    )
                )
        session.add_all(instances)
