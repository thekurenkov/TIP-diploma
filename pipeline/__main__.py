"""
Главная точка входа для пайплайна
    python -m pipeline --mode once      # Разовый запуск
    python -m pipeline --mode schedule  # Запланированный режим
"""
from __future__ import annotations

import argparse
import logging
import sys
from time import perf_counter

from .config import get_pipeline_settings
from .orchestrator import run_full_pipeline
from .scheduler import start_pipeline_scheduler


def setup_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        force=True  # Перебиваем любые старые настройки
    )


def main() -> int:
    print(">>> [pipeline] main() started")
    
    parser = argparse.ArgumentParser(
        description="Пайплайн сбора и обработки статей"
    )
    parser.add_argument(
        "--mode",
        type=str,
        required=True,
        choices=["once", "schedule"],
        help="Режим работы: once (разово) или schedule (по расписанию)"
    )
    parser.add_argument(
        "--log-level",
        type=str,
        default=None,
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Уровень логирования (по умолчанию из переменной LOG_LEVEL или INFO)"
    )
    
    args = parser.parse_args()
    print(f">>> [pipeline] args: mode={args.mode}")
    
    # Загружаем настройки
    settings = get_pipeline_settings()
    log_level = args.log_level or settings.log_level
    
    # Настройка логирования
    setup_logging(log_level)
    logger = logging.getLogger(__name__)
    
    logger.info("Pipeline модуль инициализирован")
    logger.info(f"Режим работы: {args.mode}")
    logger.info(f"Уровень логирования: {log_level}")
    
    t0 = perf_counter()
    
    try:
        if args.mode == "once":
            logger.info("Запуск в режиме 'once' (разовый цикл)")
            stats = run_full_pipeline()
            
            if stats.get("success"):
                logger.info(">>> [pipeline] main() finished successfully")
                return 0
            else:
                logger.error(f">>> [pipeline] main() finished with errors: {stats.get('errors')}")
                return 1
        
        elif args.mode == "schedule":
            logger.info("Запуск в режиме 'schedule' (по расписанию)")
            start_pipeline_scheduler()
            # Эта функция блокирующая, вернётся только при Ctrl+C
            logger.info(">>> [pipeline] scheduler stopped")
            return 0
        
    except Exception as e:
        logger.exception(f">>> [pipeline] EXCEPTION: {e}")
        print(f">>> [pipeline] EXCEPTION: {e!r}")
        return 1
    
    finally:
        dt = perf_counter() - t0
        print(f">>> [pipeline] main() finished in {dt:.2f} s")


if __name__ == "__main__":
    sys.exit(main())
