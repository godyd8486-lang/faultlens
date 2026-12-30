"""Knowledge base loading for FaultLens.

Everything the system reasons about is local JSON under ``data/``:

``equipment.json``    the asset register (ids, specs, spare parts)
``faults.json``       fault library: symptoms, causes, checks, fix, severity
``safety_rules.json`` deterministic safety gate rules
``cases.json``        seed of past cases (the runtime store is SQLite)

The fault library and the asset register are written for this prototype: they are
plausible industrial content, not an OEM manual. That is stated in the README and
in every report the system produces.
"""

from __future__ import annotations

import json
import os
from functools import lru_cache

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


def _load(name: str):
    with open(os.path.join(DATA_DIR, name), encoding="utf-8") as fh:
        return json.load(fh)


@lru_cache(maxsize=1)
def equipment() -> dict:
    return {e["id"]: e for e in _load("equipment.json")["equipment"]}


@lru_cache(maxsize=1)
def faults() -> list[dict]:
    return _load("faults.json")["faults"]


@lru_cache(maxsize=1)
def safety_rules() -> list[dict]:
    return _load("safety_rules.json")["rules"]


@lru_cache(maxsize=1)
def seed_cases() -> list[dict]:
    path = os.path.join(DATA_DIR, "cases.json")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)["cases"]


def fault_by_id(fault_id: str) -> dict | None:
    for f in faults():
        if f["id"] == fault_id:
            return f
    return None


def fault_by_code(code: str) -> dict | None:
    code = code.strip().upper()
    for f in faults():
        if f["code"].upper() == code:
            return f
    return None


def equipment_by_id(eq_id: str) -> dict | None:
    return equipment().get(eq_id.strip().upper())


def document_text(fault: dict) -> str:
    """The searchable text of one fault record."""
    # the title is indexed twice: it is the best single summary of the record
    parts = [fault["title"], fault["title"], fault["code"], " ".join(fault["symptoms"]),
             " ".join(fault["causes"]), " ".join(fault["checks"]), fault["fix"]]
    return " ".join(parts)
