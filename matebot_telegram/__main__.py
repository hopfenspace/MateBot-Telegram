#!/usr/bin/env python3

import sys
import argparse
import logging.config

from matebot_telegram import application, config


def get_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", help="path to the configuration file")
    return parser


def main() -> int:
    args = get_parser().parse_args()
    if args.config:
        config.setup_configuration(args.config)
    if not hasattr(config, "config"):
        print("Failed to read configuration file. Make sure a config file exists and is readable.", file=sys.stderr)
        return 1

    logging.config.dictConfig(config.config.logging)
    logger = logging.getLogger("root")

    # The HTTP library logs all URLs, which contain the secret bot token
    for name in ("httpx", "httpcore"):
        if logging.getLogger(name).level == logging.NOTSET:
            logging.getLogger(name).setLevel(logging.WARNING)

    logger.info("Starting bot...")
    application.build(config.config).run_polling(bootstrap_retries=-1)
    return 0


if __name__ == "__main__":
    exit(main())
