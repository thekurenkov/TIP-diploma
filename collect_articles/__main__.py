from __future__ import annotations

import argparse
import logging

from .collectors import ALL_COLLECTORS
from pipeline.config import get_pipeline_settings
from .service import run_collectors

from time import perf_counter


def main() -> None:
    print(">>> [collect_articles] main() started")  # 1

    parser = argparse.ArgumentParser(description="Сбор статей из подключенных источников.")
    parser.add_argument(
        "--mode",
        choices=["once", "schedule"],
        default="once",
        help="Выполнить один цикл или запустить планировщик (каждые 4 часа по умолчанию).",
    )
    args = parser.parse_args()
    print(f">>> [collect_articles] args: mode={args.mode}")  # 2

    t0 = perf_counter()

    # Логирование — принудительно на stdout
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        force=True,  # важно: перебьёт любые старые настройки
    )
    logging.info("main() logging configured")

    try:
        settings = get_pipeline_settings()
        print(f">>> [collect_articles] settings.lookback_years = {settings.lookback_years}")  # 3
        print(">>> [collect_articles] running collectors once...")  # 6
        run_collectors(ALL_COLLECTORS, lookback_years=settings.lookback_years)
        print(">>> [collect_articles] run_collectors() finished")  # 7

    except Exception as e:
        logging.exception("Unhandled exception in main(): %s", e)
        print(f">>> [collect_articles] EXCEPTION: {e!r}")
    finally:
        dt = perf_counter() - t0
        print(f">>> [collect_articles] main() finished in {dt:.2f} s")


if __name__ == "__main__":
    main()
