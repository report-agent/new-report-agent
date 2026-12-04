"""Reconcile interrupted template orders offline; defaults to read-only dry-run.

Run from backend: python -m scripts.recover_template_orders --share-dir .deer-flow/share
Back up the ledger and stop ALL generating workers before applying.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from uuid import UUID

from sqlalchemy.orm import sessionmaker


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user-id", type=UUID, required=True, help="Internal fin_user UUID; never a platform ID or email")
    parser.add_argument("--share-dir", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--workers-stopped", action="store_true")
    parser.add_argument("--refund-missing", action="store_true", help="Only after reviewing missing artifacts and OBS; ambiguity still requires manual review")
    args = parser.parse_args()
    if args.apply and not args.workers_stopped:
        parser.error("--apply requires --workers-stopped; stop all workers sharing this business database")
    from dotenv import load_dotenv

    load_dotenv()
    from prism_ext.business_db import create_business_engine
    from prism_ext.template_recovery import recover_orders

    engine = create_business_engine()
    try:
        results = recover_orders(sessionmaker(bind=engine, expire_on_commit=False), args.share_dir, apply=args.apply, workers_stopped=args.workers_stopped, refund_missing=args.refund_missing, user_id=str(args.user_id))
        print(json.dumps({"dry_run": not args.apply, "orders": results}, ensure_ascii=False, indent=2))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
