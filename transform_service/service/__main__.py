
import argparse
import logging
import os

from .core import JsonSink, Transformer
from .mqtt_io import consume, publish_demo
from .templates import FixtureTemplates, PostgresTemplates, seed_demo
from .integrations.scada.publisher import main as publish_scada
from .integrations.vertica.publisher import main as publish_vertica


def main():
    parser = argparse.ArgumentParser(description="Modbus register transformation service")
    parser.add_argument(
        "command",
        choices=["consume", "publish-demo", "seed-demo", "publish-scada", "publish-vertica"],
    )
    args = parser.parse_args()
    level_name = os.getenv("LOG_LEVEL", "DEBUG").upper()
    allowed_levels = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
    if level_name not in allowed_levels:
        parser.error("LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR, or CRITICAL")
    level = getattr(logging, level_name)
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    dsn = os.getenv("DATABASE_URL")

    if args.command == "seed-demo":
        seed_demo(dsn)
    elif args.command == "publish-demo":
        publish_demo()
    elif args.command == "publish-scada":
        publish_scada()
    elif args.command == "publish-vertica":
        publish_vertica()
    else:
        backend = os.getenv("TEMPLATE_BACKEND", "fixture")
        if backend == "fixture":
            templates = FixtureTemplates()
        elif backend == "postgres":
            templates = PostgresTemplates(dsn)
        else:
            parser.error("TEMPLATE_BACKEND must be fixture or postgres")
        timeout = float(os.getenv("STARLARK_TIMEOUT", "3"))
        if not 0 < timeout <= 10:
            parser.error("STARLARK_TIMEOUT must be in (0, 10] seconds")
        consume(Transformer(templates, JsonSink(os.getenv("OUTPUT_DIR", "./output")), timeout))


if __name__ == "__main__":
    main()
