"""Validate Modbus register ranges and parameter slots without a database."""


class StructureError(ValueError):
    """Ошибочная конфигурация: текст показываем оператору как есть."""


def register_width(raw_data_type: str) -> int:
    return 2 if raw_data_type == "uint32" else 1


def validate_slots(slots, parameters):
    """Check all occupied words, allowing only distinct bits to share one."""
    if not 1 <= len(slots) <= 125 * 16:
        raise StructureError("Укажите хотя бы один параметр, максимум 125 слов по 16 бит")
    occupied, keys, positions = {}, set(), set()
    for slot in slots:
        param = parameters.get(slot["parameter_id"])
        if not param:
            raise StructureError("Параметр не найден. Обновите список")
        key = param["output_key"]
        if not key or key in keys:
            raise StructureError(f"Пустой или повторный ключ результата: {key}")
        keys.add(key)
        position = param.get("code")
        if position:
            if position.lower() in positions:
                raise StructureError(f"Повтор позиции параметра: {position}")
            positions.add(position.lower())
        offset = slot["modbus_offset"]
        width = register_width(param["raw_data_type"])
        if type(offset) is not int or offset < 0 or offset + width > 125:
            raise StructureError(f"{key} выходит за пределы блока из 125 регистров")
        bit = param["bit"]
        mask = 0xffff if bit is None else 1 << bit
        for word in range(offset, offset + width):
            if occupied.get(word, 0) & mask:
                raise StructureError(f"Пересечение регистров: {key}, смещение +{word}")
            occupied[word] = occupied.get(word, 0) | mask


def check_block(existing, location_id, base_address, words, keys):
    if type(base_address) is not int or not 0 <= base_address <= 65535:
        raise StructureError("Базовый адрес — целое 0..65535")
    if not 1 <= words <= 125 or base_address + words > 65536:
        raise StructureError(f"За границами блока Modbus: 0x{base_address:04X} + {words} слов")
    for block in existing:
        start = block["base_address"]
        if base_address < start + block["words"] and start < base_address + words:
            raise StructureError(
                f"Регистр 0x{max(start, base_address):04X} уже занят — {block['location_name']}"
            )
        if block["location_id"] != location_id:
            continue
        clash = sorted(set(keys).intersection(block["keys"]))
        if clash:
            raise StructureError(f"Ключи уже используются на объекте: {', '.join(clash)}")


def expand(groups):
    if sum(g.count for g in groups) > 512 or sum(g.count * len(g.fields) for g in groups) > 10000:
        raise StructureError("Разделите карту на части до 512 объектов и 10 000 точек")
    objects = {}
    ranges = []
    for group in groups:
        if not group.prefix and group.count != 1:
            raise StructureError("Общие датчики образуют одну группу")
        slots, parameters = [], {}
        width = 0
        for i, f in enumerate(group.fields):
            if (f.type == "bit") != (f.bit is not None) or (
                f.type == "bit" and (f.unit or f.scale != 1)
            ):
                raise StructureError(f"{f.key}: для бита укажите номер, множитель 1, без единицы")
            slots.append({"modbus_offset": f.offset, "parameter_id": i})
            parameters[i] = {"code": f.position or f.key, "output_key": f.key, "raw_data_type": f.type, "bit": f.bit}
            width = max(width, f.offset + register_width(f.type))
        validate_slots(slots, parameters)
        for i in range(group.count):
            name = f"{group.prefix.upper()}{group.first + i:02d}" if group.prefix else "ROOM"
            if name in objects:
                raise StructureError(f"Повторяется объект {name}")
            start = group.start + group.step * i
            check_block(ranges, name, start, width, [])
            ranges.append(dict(location_id=name, location_name=name, base_address=start, words=width, keys=[]))
            objects[name] = (group, start, width)
    return objects
