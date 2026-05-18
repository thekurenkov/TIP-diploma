from __future__ import annotations

import argparse
import logging

from .db import init_db
from .processor import process_batch


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%Y-%m-%d %H:%M:%S [%(levelname)s] %(message)s",
    )


def main(argv: list[str] | None = None) -> int:
    setup_logging()

    parser = argparse.ArgumentParser(description="Process articles with OpenRouter TI extractor")
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args(argv)

    init_db()
    process_batch(limit=args.limit)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
