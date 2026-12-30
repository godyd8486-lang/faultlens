"""Case memory: what the system learned from earlier jobs, stored in SQLite.

Two things live here:

* the **case store** — every diagnosis with its equipment, top fault, issued
  permits and the human outcome once it is known (``confirmed`` / ``wrong``);
* a **similarity boost** — when a new query matches a past case whose outcome was
  confirmed, the same fault gets a small retrieval bonus. The system therefore
  gets better on the equipment it has actually seen, which is the only kind of
  "learning" a 16-day prototype can honestly claim.

The database defaults to ``faultlens.db`` next to the package; tests use ``:memory:``.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time

from .retrieval import rank

DEFAULT_DB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "faultlens.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    query TEXT NOT NULL,
    equipment_id TEXT,
    fault_id TEXT,
    permits TEXT,
    blocked INTEGER,
    verdict TEXT,
    outcome TEXT,
    note TEXT
);
"""


class CaseMemory:
    def __init__(self, path: str = DEFAULT_DB):
        self.path = path
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # ------------------------------------------------------------------ write
    def add_case(self, query: str, equipment_id: str | None, fault_id: str | None,
                 permits: list[str], blocked: int, verdict: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO cases (created_at, query, equipment_id, fault_id, permits, blocked, verdict)"
            " VALUES (?,?,?,?,?,?,?)",
            (time.strftime("%Y-%m-%dT%H:%M:%S"), query, equipment_id, fault_id,
             json.dumps(permits, ensure_ascii=False), blocked, verdict))
        self.conn.commit()
        return int(cur.lastrowid)

    def feedback(self, case_id: int, outcome: str, note: str = "") -> bool:
        if outcome not in ("confirmed", "wrong", "unknown"):
            raise ValueError("outcome must be confirmed / wrong / unknown")
        cur = self.conn.execute("UPDATE cases SET outcome=?, note=? WHERE id=?",
                                (outcome, note, case_id))
        self.conn.commit()
        return cur.rowcount > 0

    # ------------------------------------------------------------------- read
    def count(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM cases").fetchone()[0])

    def all_cases(self) -> list[dict]:
        cols = ["id", "created_at", "query", "equipment_id", "fault_id", "permits",
                "blocked", "verdict", "outcome", "note"]
        rows = self.conn.execute(f"SELECT {','.join(cols)} FROM cases ORDER BY id").fetchall()
        return [dict(zip(cols, r)) for r in rows]

    def boost(self, query: str, top_k: int = 3) -> dict[str, float]:
        """fault_id -> bonus derived from similar, confirmed past cases."""
        cases = self.all_cases()
        if not cases:
            return {}
        docs = [f"{c['query']} {c['equipment_id'] or ''}" for c in cases]
        out: dict[str, float] = {}
        for idx, score in rank(query, docs, top_k=top_k):
            case = cases[idx]
            if not case["fault_id"] or case["outcome"] != "confirmed":
                continue
            similarity = score / (score + 6.0)          # squash to 0..1
            out[case["fault_id"]] = max(out.get(case["fault_id"], 0.0), 0.35 * similarity)
        return out

    def stats(self) -> dict:
        rows = self.conn.execute(
            "SELECT outcome, COUNT(*) FROM cases GROUP BY outcome").fetchall()
        return {"total": self.count(), "by_outcome": {k or "pending": v for k, v in rows}}


def seed(memory: CaseMemory, cases: list[dict]) -> int:
    """Load seed cases (used by the demo and the evaluation)."""
    n = 0
    for c in cases:
        memory.add_case(c["query"], c.get("equipment_id"), c.get("fault_id"),
                        c.get("permits", []), int(c.get("blocked", 0)),
                        c.get("verdict", "PROCEED"))
        if c.get("outcome"):
            memory.feedback(memory.all_cases()[-1]["id"], c["outcome"], c.get("note", ""))
        n += 1
    return n
