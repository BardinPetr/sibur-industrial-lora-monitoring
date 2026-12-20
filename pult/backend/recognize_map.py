"""Recognize one register document and save a portable YAML draft."""
import argparse
from pathlib import Path
import sys

from fastapi import HTTPException

from map_documents import extract, MAX_SIZE, recognize
from portable_map import dump_map, PortableMapError


def convert(filename, content):
    """Shared by the command-line and local browser versions of the utility."""
    result = recognize(extract(filename, content))
    groups = result["groups"]
    data = dump_map({"groups": [g.model_dump() for g in groups], "warnings": result["warnings"]})
    return data, sum(g.count * len(g.fields) for g in groups), result["warnings"], result.get("cost")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Распознать карту регистров и сохранить черновик YAML.")
    parser.add_argument("document", type=Path, help="Исходный PDF, DOCX, XLSX или TXT")
    parser.add_argument("-o", "--output", required=True, type=Path, help="Новый файл .yaml или .yml")
    args = parser.parse_args(argv)
    if args.output.suffix.lower() not in (".yaml", ".yml"):
        parser.error("Укажите выходной файл .yaml или .yml")
    if args.output.exists():
        parser.error("Выходной файл уже существует")
    if not args.output.parent.is_dir():
        parser.error("Каталог выходного файла не существует")

    try:
        with args.document.open("rb") as source:
            content, _, _, _ = convert(args.document.name, source.read(MAX_SIZE + 1))
        with args.output.open("xb") as target:
            target.write(content)
    except HTTPException as exc:
        print(exc.detail, file=sys.stderr)
        return 1
    except (PortableMapError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1

    print(f"Карта сохранена в {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
