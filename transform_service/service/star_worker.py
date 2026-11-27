"""Evaluate the parameter scripts for one event in a child process."""
import json
import math
import sys
from decimal import Decimal, DecimalException
from functools import lru_cache
from pathlib import Path

from starlark_go import Starlark, StarlarkError


@lru_cache
def load_library(version):
    path = Path(__file__).with_name("stdlib") / f"v{version}.star"
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError as error:
        raise ValueError(f"Unknown standard library version {version}") from error


def quiet(*_):
    pass


def convert(parameter, order):
    engine = Starlark()
    engine.exec(load_library(parameter["library_version"]), print=quiet)
    engine.exec(parameter["source"], print=quiet)
    engine.set(words=parameter["words"], order=order)
    value = engine.eval("convert(words, order)", print=quiet)
    if parameter["data_type"] == "boolean":
        if type(value) is not bool or Decimal(parameter["multiplier"]) != 1:
            raise ValueError("Expected boolean output and multiplier 1")
        return value
    if type(value) not in (int, float) or (type(value) is float and not math.isfinite(value)):
        raise ValueError("Expected a finite number")
    scaled = float(Decimal(str(value)) * Decimal(parameter["multiplier"]))
    if not math.isfinite(scaled):
        raise ValueError("Scaled value is outside the double range")
    return scaled


def main():
    job = json.load(sys.stdin)
    result = {}
    for parameter in job["parameters"]:
        key = parameter["output_key"]
        try:
            result[key] = convert(parameter, job["order"])
        except (StarlarkError, ValueError, DecimalException, OverflowError) as error:
            print(f"{key}: {error}"[:512], file=sys.stderr)
            return 2
    print(json.dumps(result, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
