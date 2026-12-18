"""Remove scans that fixed nothing (and repositories left with no scans).

Usage, from the backend folder with the venv active:
    python scripts/remove_empty_scans.py          # only lists what would be removed
    python scripts/remove_empty_scans.py --yes    # removes it (permanent)
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import delete, func, select  # noqa: E402

from app.db.models import AgentStep, Finding, Repo, Scan  # noqa: E402
from app.db.session import session_scope  # noqa: E402


def main() -> None:
    really = "--yes" in sys.argv[1:]
    with session_scope() as db:
        fixed = dict(db.execute(select(Finding.scan_id, func.count())
                                .where(Finding.status == "fixed").group_by(Finding.scan_id)).all())
        empty = [s for s in db.scalars(select(Scan).order_by(Scan.created_at)).all() if not fixed.get(s.id)]
        for s in empty:
            print(f"{'removing' if really else 'would remove'}: {s.repo.owner}/{s.repo.name}  "
                  f"{s.status}  {s.created_at:%Y-%m-%d %H:%M}  ({s.id})")
        print(f"\n{len(empty)} scan(s) with 0 fixed; {len(fixed)} scan(s) with fixes are kept.")
        if not really:
            print("Nothing was changed. Run again with --yes to remove them.")
            return
        ids = [s.id for s in empty]
        if ids:
            db.execute(delete(AgentStep).where(AgentStep.scan_id.in_(ids)))
            for s in empty:
                db.delete(s)  # findings and events go with the scan
            db.flush()
        orphans = [r for r in db.scalars(select(Repo)).all() if not r.scans]
        for r in orphans:
            db.delete(r)
        print(f"Removed {len(ids)} scan(s) and {len(orphans)} repository record(s) with no scans left.")


if __name__ == "__main__":
    main()
