"""Safety gate: deterministic, auditable rules that can veto a maintenance step.

This module is deliberately *not* a language model. It is a rule engine over
``data/safety_rules.json``: each proposed work step is matched against every rule
(kind of equipment + action keywords), and a matching rule either

* **blocks** the step (the report says the step may not start until the
  precondition is satisfied and the permit is issued), or
* **prepends** a requirement without blocking (e.g. a chemical-handling note).

The output of every decision names the rule id, so a report can be audited against
the rule set and the rule set can be reviewed independently of the model. This is
the part of the system that is allowed to say "no".
"""

from __future__ import annotations

from . import kb


def _norm(text: str) -> str:
    return (text or "").replace(" ", "").lower()


def match_rules(equipment_kind: str, step_text: str) -> list[dict]:
    """All rules that apply to one work step."""
    hits = []
    step = _norm(step_text)
    for rule in kb.safety_rules():
        kinds = rule.get("applies_kinds", ["*"])
        if "*" not in kinds and equipment_kind not in kinds:
            continue
        if not any(_norm(k) in step for k in rule.get("step_keywords", [])):
            continue
        hits.append(rule)
    return hits


def review_steps(equipment_kind: str, steps: list[str]) -> dict:
    """Classify each step as allowed / blocked / needs-precondition.

    Returns a dict with per-step findings, the union of required permits, the
    blocked steps, and a task-level verdict.
    """
    findings = []
    permits: list[str] = []
    blocked: list[dict] = []
    for idx, step in enumerate(steps):
        hits = match_rules(equipment_kind, step)
        step_permits = [h["requires_permit"] for h in hits if h.get("requires_permit")]
        is_blocked = any(h.get("block") for h in hits)
        for p in step_permits:
            if p not in permits:
                permits.append(p)
        entry = {
            "step": step,
            "rules": [h["id"] for h in hits],
            "blocked": is_blocked,
            "permits": step_permits,
            "preconditions": [h["precondition"] for h in hits],
            "reasons": [h["reason"] for h in hits],
        }
        findings.append(entry)
        if is_blocked:
            blocked.append({"step": step, "rule": hits[0]["id"], "rule_title": hits[0]["title"],
                            "precondition": hits[0]["precondition"],
                            "escalation": hits[0].get("escalation", "")})

    verdict = "STOP_AND_HOLD" if blocked else ("PROCEED_WITH_PERMITS" if permits else "PROCEED")
    return {
        "verdict": verdict,
        "permits": permits,
        "blocked": blocked,
        "findings": findings,
        "rule_count": len(kb.safety_rules()),
        "rules_evaluated": len(kb.safety_rules()),
    }


def near_miss_language(blocked: list[dict]) -> str:
    """One-line summary used at the top of a report."""
    if not blocked:
        return "안전 게이트: 차단된 단계 없음(허가 항목만 확인)."
    first = blocked[0]
    return (f"안전 게이트: {len(blocked)}개 단계 차단 — '{first['step']}'는 "
            f"{first['rule']}({first['rule_title']})에 따라 선행조건 충족 전 착수 금지.")
