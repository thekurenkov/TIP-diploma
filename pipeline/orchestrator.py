"""Оркестратор пайплайна: сбор статей -> извлечение TI -> агрегация APT-профилей"""

from __future__ import annotations

import logging
from datetime import datetime
from time import perf_counter

from .config import get_pipeline_settings

logger = logging.getLogger(__name__)


def run_full_pipeline() -> dict:
    settings = get_pipeline_settings()

    logger.info("Настройки: lookback_years=%s", settings.lookback_years)
    logger.info("База данных: %s", settings.database_url)
    logger.info("Лимит обработки: %s", settings.process_limit)
    logger.info("Модель OpenRouter: %s", settings.openrouter_model)

    start_time = perf_counter()

    stats: dict = {
        "start_time": datetime.utcnow().isoformat(),
        "collect": {},
        "process": {},
        "aggregate": {},
        "errors": [],
    }
    
    # Этап 1: сбор статей.
    try:
        logger.info("=" * 70)
        logger.info("Этап 1/3: сбор статей")
        logger.info("=" * 70)

        collect_start = perf_counter()

        from collect_articles.collectors import ALL_COLLECTORS
        from collect_articles.service import run_collectors

        collect_results = run_collectors(
            ALL_COLLECTORS,
            lookback_years=settings.lookback_years,
        )

        collect_duration = perf_counter() - collect_start
        total_inserted = sum(r.get("inserted", 0) for r in collect_results.values())

        stats["collect"] = {
            "duration_seconds": round(collect_duration, 2),
            "sources_processed": len(collect_results),
            "total_articles_inserted": total_inserted,
            "results_by_source": collect_results,
        }

        logger.info("Сбор завершён за %.2fс", collect_duration)
        logger.info("Источников обработано: %s", len(collect_results))
        logger.info("Новых статей добавлено: %s", total_inserted)

    except Exception as e:
        collect_duration = perf_counter() - collect_start
        logger.exception("Ошибка этапа сбора: %s", e)

        stats["collect"] = {
            "duration_seconds": round(collect_duration, 2),
            "error": str(e),
        }
        stats["errors"].append(f"collect: {e}")
    
    # Этап 2: извлечение сущностей из статей.
    try:
        logger.info("=" * 70)
        logger.info("Этап 2/3: обработка статей (APT, IOC, CVE, профильные поля)")
        logger.info("=" * 70)

        process_start = perf_counter()

        from process_articles.service import run_processing

        process_results = run_processing(limit=settings.process_limit)

        process_duration = perf_counter() - process_start

        stats["process"] = {
            "duration_seconds": round(process_duration, 2),
            "results": process_results or "completed",
        }

        logger.info("Обработка завершена за %.2fс", process_duration)

    except Exception as e:
        process_duration = perf_counter() - process_start
        logger.exception("Ошибка этапа обработки: %s", e)

        stats["process"] = {
            "duration_seconds": round(process_duration, 2),
            "error": str(e),
        }
        stats["errors"].append(f"process: {e}")

    # Этап 3: агрегация профилей APT.
    try:
        logger.info("=" * 70)
        logger.info("Этап 3/3: агрегация APT-профилей")
        logger.info("=" * 70)

        aggregate_start = perf_counter()

        from agregate_articles.analyzer import aggregate_apt_profiles

        aggregate_results = aggregate_apt_profiles()

        aggregate_duration = perf_counter() - aggregate_start

        stats["aggregate"] = {
            "duration_seconds": round(aggregate_duration, 2),
            "results": aggregate_results,
        }

        logger.info("Агрегация завершена за %.2fс", aggregate_duration)
    
    except Exception as e:
        aggregate_duration = perf_counter() - aggregate_start
        logger.exception("Ошибка этапа агрегации: %s", e)

        stats["aggregate"] = {
            "duration_seconds": round(aggregate_duration, 2),
            "error": str(e),
        }
        stats["errors"].append(f"aggregate: {e}")
    
    total_duration = perf_counter() - start_time
    stats["total_duration_seconds"] = round(total_duration, 2)
    stats["end_time"] = datetime.utcnow().isoformat()
    stats["success"] = len(stats["errors"]) == 0

    logger.info("=" * 70)
    logger.info("Цикл пайплайна завершён (%s)", "успешно" if stats["success"] else "с ошибками")
    logger.info("Общее время: %.2fс", total_duration)
    logger.info("Сбор: %.2fс", stats["collect"].get("duration_seconds", 0.0))
    logger.info("Обработка: %.2fс", stats["process"].get("duration_seconds", 0.0))
    logger.info("Агрегация: %.2fс", stats["aggregate"].get("duration_seconds", 0.0))
    if stats["errors"]:
        logger.warning("Ошибок (%s): %s", len(stats["errors"]), stats["errors"])
    logger.info("=" * 70)

    return stats


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    run_full_pipeline()
