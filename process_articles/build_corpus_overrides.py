from __future__ import annotations

import argparse
import os

from .auto_overrides import auto_update_overrides


def main() -> int:
    parser = argparse.ArgumentParser(description="Построение авто-кандидатов для corpus_overrides")
    parser.add_argument("--out", type=str, default="process_articles/corpus_report.json")
    parser.add_argument("--apply", action="store_true", help="Применить безопасные кандидаты в corpus_overrides.json")
    parser.add_argument("--min-alias-count", type=int, default=2)
    parser.add_argument("--min-domain-count", type=int, default=5)
    parser.add_argument("--min-email-local-count", type=int, default=3)
    parser.add_argument("--min-email-count", type=int, default=3)
    args = parser.parse_args()

    if "DATABASE_URL" not in os.environ:
        os.environ["DATABASE_URL"] = "postgresql+psycopg://postgres:postgres@localhost:60000/articles"

    stats = auto_update_overrides(
        enabled=True,
        apply_changes=args.apply,
        write_report=True,
        report_path=args.out,
        min_alias_count=args.min_alias_count,
        min_domain_count=args.min_domain_count,
        min_email_local_count=args.min_email_local_count,
        min_email_count=args.min_email_count,
    )

    print(f"Отчёт сохранён: {args.out}")
    print(f"rows_scanned: {stats.get('rows_scanned', 0)}")
    print(f"candidate_aliases: {stats.get('candidate_aliases', 0)}")
    print(f"candidate_domain_blocklist: {stats.get('candidate_domain_blocklist', 0)}")
    print(f"candidate_email_local_blocklist: {stats.get('candidate_email_local_blocklist', 0)}")
    print(f"candidate_email_blocklist: {stats.get('candidate_email_blocklist', 0)}")
    print(f"applied: {stats.get('applied', False)}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
