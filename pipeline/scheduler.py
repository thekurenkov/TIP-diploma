"""Единый планировщик для периодического запуска пайплайна"""

from __future__ import annotations

import logging

from apscheduler.schedulers.blocking import BlockingScheduler

from pipeline.config import get_pipeline_settings
from pipeline.orchestrator import run_full_pipeline

logger = logging.getLogger(__name__)


def start_pipeline_scheduler() -> None:
    """Запускает первичный цикл и далее выполняет пайплайн по интервалу."""

    settings = get_pipeline_settings()

    logger.info("=" * 70)
    logger.info("ИНИЦИАЛИЗАЦИЯ ПЛАНИРОВЩИКА ПАЙПЛАЙНА")
    logger.info("=" * 70)
    logger.info("Интервал: каждые %s часов", settings.interval_hours)
    logger.info("База данных: %s", settings.database_url)
    logger.info("Период lookback: %s лет", settings.lookback_years)
    logger.info("=" * 70)

    scheduler = BlockingScheduler(timezone="UTC")

    scheduler.add_job(
        func=run_full_pipeline,
        trigger="interval",
        hours=settings.interval_hours,
        id="pipeline_collect_and_process",
        name="Цикл: сбор + обработка",
        replace_existing=True,
    )

    logger.info("Планировщик настроен. Запускаем первый цикл немедленно...")

    try:
        run_full_pipeline()
        logger.info("Первый цикл завершён. Следующий запуск через %s ч.", settings.interval_hours)
        logger.info("Планировщик работает. Нажмите Ctrl+C для остановки.")
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Получен сигнал остановки. Завершение планировщика...")
        scheduler.shutdown()
        logger.info("Планировщик остановлен")


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    start_pipeline_scheduler()
