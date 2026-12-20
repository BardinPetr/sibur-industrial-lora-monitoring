"""Versioned, data-only register maps for transfer between pult installations."""
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError
import yaml
from yaml.events import AliasEvent, ScalarEvent
from yaml.nodes import ScalarNode

from map_schema import Group
from modbus_layout import expand, StructureError

VERSION = 1
MAX_YAML_SIZE = 4 * 1024**2
MAX_WARNING_LENGTH = 300
# A point mapping takes 15 nodes with all seven keys present.
MAX_YAML_NODES = 160_000
MAX_YAML_DEPTH = 6


class PortableMapError(ValueError):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


class PortableDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    groups: list[Group] = Field(min_length=1, max_length=64)
    warnings: list[Annotated[str, Field(max_length=MAX_WARNING_LENGTH)]] = Field(
        default_factory=list, max_length=20
    )


class MapLoader(yaml.SafeLoader):
    def __init__(self, stream):
        self.depth = 0
        self.nodes = 0
        super().__init__(stream)

    def compose_node(self, parent, index):
        self.depth += 1
        self.nodes += 1
        event = self.peek_event()
        try:
            if self.depth > MAX_YAML_DEPTH or self.nodes > MAX_YAML_NODES:
                raise PortableMapError(422, "Слишком сложная структура переносимой карты")
            if isinstance(event, AliasEvent) or event.anchor is not None or event.tag is not None:
                raise PortableMapError(422, "В переносимой карте запрещены ссылки, якоря и явные теги YAML")
            if isinstance(event, ScalarEvent) and len(event.value) > MAX_WARNING_LENGTH:
                raise PortableMapError(422, "Слишком длинное значение в переносимой карте")
            return super().compose_node(parent, index)
        finally:
            self.depth -= 1

    def construct_mapping(self, node, deep=False):
        mapping = {}
        for key_node, value_node in node.value:
            if not isinstance(key_node, ScalarNode) or key_node.tag != "tag:yaml.org,2002:str":
                raise PortableMapError(422, "Ключи переносимой карты должны быть строками")
            key = key_node.value
            if key in mapping:
                raise PortableMapError(422, "В переносимой карте повторяется ключ YAML")
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def _validate_draft(value):
    try:
        draft = PortableDraft.model_validate(value, strict=True)
    except ValidationError as exc:
        issue = exc.errors(include_input=False, include_url=False)[0]
        location = issue["loc"]
        if issue["type"] == "extra_forbidden":
            message = "Лишнее поле"
            location = location[:-1]
        else:
            message = "Недопустимое или отсутствующее значение"
        path = ".".join(map(str, location))
        raise PortableMapError(422, f"{message} в переносимой карте" + (f" ({path})" if path else "")) from exc

    descriptions = [*draft.warnings, *(p.unit for group in draft.groups for p in group.fields)]
    if any(value and not value.isprintable() for value in descriptions):
        raise PortableMapError(422, "Предупреждения и единицы измерения должны содержать печатные символы")
    try:
        expand(draft.groups)
    except StructureError as exc:
        raise PortableMapError(422, str(exc)) from exc
    return draft


def _check_size(content):
    if len(content) > MAX_YAML_SIZE:
        raise PortableMapError(413, "Максимальный размер переносимой карты — 4 МиБ")


def load_map(content: bytes) -> PortableDraft:
    _check_size(content)
    try:
        document = yaml.load(content.decode("utf-8-sig"), Loader=MapLoader)
    except PortableMapError:
        raise
    except (ValueError, yaml.YAMLError) as exc:
        raise PortableMapError(400, "Не удалось прочитать YAML в UTF-8") from exc
    if not isinstance(document, dict):
        raise PortableMapError(422, "Переносимая карта должна быть объектом YAML")
    version = document.pop("version", None)
    if type(version) is not int or version != VERSION:
        raise PortableMapError(422, f"Нужна версия переносимой карты {VERSION}")
    if "warnings" not in document:
        raise PortableMapError(422, "В переносимой карте нет списка warnings")
    return _validate_draft(document)


def dump_map(value) -> bytes:
    draft = _validate_draft(value)
    content = yaml.safe_dump(
        {"version": VERSION, **draft.model_dump(exclude_none=True)}, allow_unicode=True, sort_keys=False
    ).encode("utf-8")
    _check_size(content)
    return content
