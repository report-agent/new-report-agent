"""Add article provenance conservatively; preview unless --apply is supplied."""

from __future__ import annotations

import argparse
import json

from sqlalchemy import inspect, text

from prism_ext.business_db import create_business_engine


def migrate(engine, *, apply: bool = False) -> dict:
    columns = {column["name"] for column in inspect(engine).get_columns("fin_article")}
    if "source_type" in columns:
        return {"action": "already_present", "applied": False}
    sql = "ALTER TABLE fin_article ADD COLUMN source_type VARCHAR(16) NOT NULL DEFAULT 'unknown'"
    if apply:
        with engine.begin() as db:
            db.execute(text(sql))
    return {"action": "add_source_type", "sql": sql, "applied": apply, "legacy_source": "unknown"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    engine = create_business_engine()
    try:
        print(json.dumps(migrate(engine, apply=args.apply)))
    finally:
        engine.dispose()
