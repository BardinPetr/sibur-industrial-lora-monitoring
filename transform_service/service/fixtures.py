"""Synthetic measurements and versioned configuration based on the supplied map."""
from .model import Parameter, Poll

# Unit codes are machine identifiers. Display symbols belong to the dictionary.
UNITS = {"deg_c": "°C", "percent": "%", "mg_m3": "мг/м³",
         "mmhg": "мм рт. ст.", "watt": "Вт", "kwh": "кВт·ч"}

# code -> type, base unit, multiplier, word count, one-parameter Starlark expression
PARAMETERS = {
    "temperature": ("double", "deg_c", "0.01", 1, "read_s16(words[0])"),
    "humidity": ("double", "percent", "0.01", 1, "words[0]"),
    "dust": ("double", "mg_m3", "0.00001", 2, "read_u32(words, order)"),
    "pressure": ("double", "mmhg", "0.1", 1, "words[0]"),
    "active_power": ("double", "watt", "0.01", 2, "read_u32(words, order)"),
    "energy": ("double", "kwh", "0.01", 2, "read_u32(words, order)"),
}
FLAG_MAPS = {
    "cc": ("door_open", "leak", "ups_bypass", "ups_low_bat"),
    "rc": ("door_open", "leak", "smoke", "fan_on"),
    "pc": ("door_open", "fan_on"),
    "room": ("room_leak", "controller_cabinet_status", "motion_1", "motion_2",
             "ac_1_run", "ac_2_run", "dehum_1_run", "dehum_2_run"),
}
# A bit assignment is a transform version family, separate from parameter meaning.
FLAG_TEMPLATES = {
    f"{layout}_{flag}": (flag, bit)
    for layout, flags in FLAG_MAPS.items() for bit, flag in enumerate(flags)
}


def conversion(expression):
    return f"def convert(words, order):\n    return {expression}\n"


# template_code -> parameter_code, multiplier, words, source
TEMPLATES = {
    code: (code, multiplier, width, conversion(expression))
    for code, (_, _, multiplier, width, expression) in PARAMETERS.items()
}
for code, (parameter_code, bit) in FLAG_TEMPLATES.items():
    TEMPLATES[code] = (parameter_code, "1", 1, conversion(f"read_bit(words[0], {bit})"))

SEMANTICS = {code: spec[:2] for code, spec in PARAMETERS.items()}
SEMANTICS.update({flag: ("boolean", None) for flag, _ in FLAG_TEMPLATES.values()})


def flags(layout, offset):
    return [(flag, f"{layout}_{flag}", offset) for flag in FLAG_MAPS[layout]]


# Each block contains start offset, word count, and (output key, transform code,
# register offset relative to the object). Every reference in the demo pins v1.
LAYOUTS = {
    "cc": {
        "cc_environment": (0, 2, [("temperature_c", "temperature", 0),
                                  ("humidity_pct", "humidity", 1)]),
        "cc_flags": (2, 1, flags("cc", 2)),
    },
    "rc": {
        "rc_full": (0, 4, [("temperature_c", "temperature", 0),
                          ("dust_mg_m3", "dust", 1), *flags("rc", 3)]),
    },
    "pc": {
        "pc_full": (0, 15, [
            ("temperature_c", "temperature", 0), ("humidity_pct", "humidity", 1),
            *((f"power_{phase}_w", "active_power", 2 + 2 * i)
              for i, phase in enumerate("abc")),
            *((f"energy_{phase}_kwh", "energy", 8 + 2 * i)
              for i, phase in enumerate("abc")),
            *flags("pc", 14),
        ]),
    },
    "room": {
        "room_environment": (0, 9, [
            *((f"temperature_{i + 1}_c", "temperature", i) for i in range(4)),
            ("dust_mg_m3", "dust", 4), ("humidity_pct", "humidity", 6),
            ("hygrometer_temperature_c", "temperature", 7), ("pressure_mmhg", "pressure", 8),
        ]),
        "room_flags": (9, 1, flags("room", 9)),
    },
}

# code, display name, type, parent code
ASSETS = [
    ("AGHK", "Демонстрационное предприятие", "enterprise", None),
    ("PIR", "Производство", "plant", "AGHK"),
    ("4400", "Титул 4400", "workshop", "PIR"),
    ("CR110", "Аппаратная", "room", "4400"),
    *((code, f"Шкаф {code}", "cabinet", "CR110")
      for code in ("CC01", "CC14", "RC01", "RC03", "PC01", "PC02")),
]

# Explicit simulator configuration. Other demo positions use the configured MQTT key.
DEMO_POSITIONS = {"temperature_c": "Temp", "humidity_pct": "Humidity"}

# object code -> exact layout family, physical base register, word order
BINDINGS = {
    "CC01": ("cc", 0x0100, "high_first"),
    "CC14": ("cc", 0x01D0, "high_first"),
    "RC01": ("rc", 0x0200, "high_first"),
    "RC03": ("rc", 0x0220, "high_first"),
    "PC01": ("pc", 0x0300, "high_first"),
    "PC02": ("pc", 0x0320, "high_first"),
    "ROOM": ("room", 0, "high_first"),
}

# The MQTT names and physical bindings are demo configuration.
ROUTES = [
    ("si23-demo-a", "cc01-env", "CC01", "cc_environment"),
    ("si23-demo-a", "cc01-flags", "CC01", "cc_flags"),
    ("si23-demo-a", "cc14-env", "CC14", "cc_environment"),
    ("si23-demo-a", "cc14-flags", "CC14", "cc_flags"),
    ("si23-demo-b", "rc01-full", "RC01", "rc_full"),
    ("si23-demo-b", "rc03-full", "RC03", "rc_full"),
    ("si23-demo-b", "pc01-full", "PC01", "pc_full"),
    ("si23-demo-b", "pc02-full", "PC02", "pc_full"),
    ("si23-demo-a", "room-env", "ROOM", "room_environment"),
    ("si23-demo-a", "room-flags", "ROOM", "room_flags"),
]

# Zero-based ChirpStack codec setting index -> configured poll for each device.
DEVICE_SETTINGS = {
    "si23-demo-a": ("cc01-env", "cc01-flags", "cc14-env", "cc14-flags",
                    "room-env", "room-flags"),
    "si23-demo-b": ("rc01-full", "rc03-full", "pc01-full", "pc02-full"),
}


def poll_for_setting(device_name, setting):
    settings = DEVICE_SETTINGS.get(device_name)
    if settings is None or setting >= len(settings):
        return None
    return settings[setting]


def make_poll(asset_code, block_code):
    layout_code, base, order = BINDINGS[asset_code]
    start, count, fields = LAYOUTS[layout_code][block_code]
    parameters = []
    for key, template_code, offset in sorted(fields, key=lambda field: field[0]):
        code, multiplier, width, source = TEMPLATES[template_code]
        data_type, unit = SEMANTICS[code]
        parameters.append(Parameter(key, code, template_code, 1, offset - start, width,
                                    data_type, unit, multiplier, 1, source))
    return Poll(asset_code, layout_code, 1, block_code, base + start, count, order, tuple(parameters))


def words(value, order="high_first"):
    parts = [value >> 16, value & 65535]
    return parts if order == "high_first" else parts[::-1]


def power(temp, humidity, quantities, flags, order="high_first"):
    return [temp & 65535, humidity] + [
        word for value in quantities for word in words(value, order)
    ] + [flags]


SAMPLES = [
    ("cc01-env", [2350, 4567]),
    ("cc01-env", [65411, 4820]),
    ("cc14-env", [0, 0]),
    ("cc14-env", [3125, 10000]),
    ("cc01-flags", [0]),
    ("cc01-flags", [5]),
    ("cc14-flags", [10]),
    ("cc14-flags", [15]),
    ("rc01-full", [2250, *words(123456), 0]),
    ("rc01-full", [65511, *words(7), 12]),
    ("rc03-full", [3400, *words(200000), 3]),
    ("rc03-full", [2100, *words(0), 8]),
    ("pc01-full", power(2680, 4400, [123456, 234567, 345678, 678901, 789012, 890123], 1)),
    ("pc01-full", power(1900, 5000, [0, 1, 65536, 100000, 0, 125], 2)),
    ("pc02-full", power(-125, 3500, [65538, 131073, 200000, 430001, 250002, 160003], 3)),
    ("pc02-full", power(2800, 6130, [10, 20, 30, 999999, 1000000, 2000000], 0)),
    ("room-env", [2200, 2210, 2250, 2260, *words(400), 4550, 2240, 7601]),
    ("room-env", [65486, 100, 350, 500, *words(120000), 6500, 400, 7498]),
    ("room-env", [2450, 2460, 2470, 2480, *words(0), 5050, 2500, 7650]),
    ("room-env", [2500, 2400, 2300, 2200, *words(65538), 3350, 2320, 7517]),
    ("room-flags", [0]),
    ("room-flags", [21]),
    ("room-flags", [170]),
    ("room-flags", [255]),
]

route_by_poll = {poll: make_poll(asset, block) for _, poll, asset, block in ROUTES}
device_by_poll = {poll: device for device, poll, _, _ in ROUTES}
MESSAGES = []
for index, (poll_id, values) in enumerate(SAMPLES, 1):
    route = route_by_poll[poll_id]
    assert len(values) == route.count
    MESSAGES.append({
        "event_id": f"demo-{index:02}",
        "device_id": device_by_poll[poll_id],
        "poll_id": poll_id,
        "observed_at": f"2026-11-10T12:00:{index:02}Z",
        "registers": {str(route.start + offset): value for offset, value in enumerate(values)},
    })


def get_modbus_data():
    return MESSAGES
