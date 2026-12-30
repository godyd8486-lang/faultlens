"""The six agents and what each one is allowed to do.

    Intake      -> normalises the request into typed fields (equipment, code, symptoms)
    Planner     -> decides which tools are worth calling and which measurements are missing
    Retriever   -> ranks the fault library (BM25 + case-memory boost), keeps citations
    Analyst     -> calls the tools, reports numbers, refuses to invent measurements
    Safety      -> runs the deterministic safety gate over the proposed work steps
    Writer      -> assembles the Korean report: diagnosis, evidence, permits, holds

Each agent takes the shared ``state`` dict, returns a patch, and never talks to the
UI directly. The orchestrator owns ordering, timing, retries and the trace, so an
agent can be replaced or re-run without touching the others.
"""

from __future__ import annotations

import re

from . import kb, safety, tools
from .retrieval import rank

EQUIPMENT_RE = re.compile(r"\b([A-Z]{1,4}-\d{2,4})\b")
CODE_RE = re.compile(r"\b([A-Z]{1,2}-[A-Z]{2}-\d{2})\b")

SYMPTOM_MAP = {
    "vibration": ["진동", "vibration", "떨림"],
    "noise": ["소음", "소리", "noise"],
    "temperature": ["온도", "과열", "발열", "temperature", "hot"],
    "leak": ["누유", "누수", "누설", "leak", "샘"],
    "trip": ["트립", "차단", "trip", "breaker"],
    "pressure": ["압력", "pressure", "토출압"],
    "flow": ["유량", "풍량", "flow", "토출량"],
    "current": ["전류", "과전류", "current", "ampere"],
    "insulation": ["절연", "insulation", "메거", "megger"],
    "flame": ["화염", "점화", "불꽃", "flame", "ignition"],
    "level": ["수위", "level"],
    "start": ["기동", "시동", "start"],
    "tracking": ["편향", "치우", "tracking", "misalign"],
}


class IntakeAgent:
    name = "Intake"

    def run(self, state: dict) -> dict:
        query = state["query"]
        eq_match = EQUIPMENT_RE.search(query.upper())
        eq_id = eq_match.group(1) if eq_match else None
        eq = kb.equipment_by_id(eq_id) if eq_id else None
        if eq is None:  # fall back to a kind mentioned in the text
            kind = next((k for k in ("pump", "motor", "compressor", "boiler", "hvac",
                                     "conveyor", "electrical")
                         if k in query.lower() or {"펌프": "pump", "모터": "motor",
                                                  "전동기": "motor", "압축기": "compressor",
                                                  "보일러": "boiler", "공조": "hvac",
                                                  "컨베이어": "conveyor", "배전": "electrical"}
                         .get(k, "§") in query), None)
            eq = {"id": None, "kind": kind, "name": kind} if kind else None
        code_match = CODE_RE.search(query.upper())
        symptoms = [s for s, keys in SYMPTOM_MAP.items()
                    if any(k.lower() in query.lower() for k in keys)]
        return {
            "entities": {
                "equipment_id": eq["id"] if eq else None,
                "equipment_kind": eq["kind"] if eq else "unknown",
                "equipment_name": eq["name"] if eq else None,
                "code": code_match.group(1) if code_match else None,
                "symptoms": symptoms,
            },
            "trace": {"agent": self.name, "action": "parse request",
                      "detail": {"equipment_id": eq["id"] if eq else None,
                                 "kind": eq["kind"] if eq else "unknown",
                                 "symptoms": symptoms}},
        }


class PlannerAgent:
    name = "Planner"

    def run(self, state: dict) -> dict:
        ent = state["entities"]
        have = state.get("measurements", {}) or {}
        plan, missing = [], []

        if ent.get("code"):
            plan.append({"tool": "fault_code_lookup", "args": {"code": ent["code"]},
                         "why": "사용자가 제시한 고장 코드를 라이브러리와 대조"})
        # a measurement that was handed over is always analysed, whatever the
        # free-text symptoms said - the numbers are the strongest evidence available
        if have.get("samples") and have.get("fs") and not any(
                p["tool"] == "vibration_fft" for p in plan):
            plan.append({"tool": "vibration_fft",
                         "args": {"samples": have["samples"], "fs": have["fs"],
                                  "rpm": have.get("rpm")},
                         "why": "제공된 진동 시계열 분석"})
        if have.get("phases") and not any(p["tool"] == "current_balance" for p in plan):
            plan.append({"tool": "current_balance", "args": {"phases": have["phases"]},
                         "why": "제공된 3상 전류로 불평형률 계산"})
        if have.get("readings") and not any(p["tool"] == "temperature_trend" for p in plan):
            plan.append({"tool": "temperature_trend",
                         "args": {"readings": have["readings"],
                                  "interval_min": have.get("interval_min", 10),
                                  "limit_c": have.get("limit_c", 80)},
                         "why": "제공된 온도 기록 추세 계산"})
        if "vibration" in ent["symptoms"] or "noise" in ent["symptoms"]:
            if have.get("samples") and have.get("fs"):
                plan.append({"tool": "vibration_fft",
                             "args": {"samples": have["samples"], "fs": have["fs"],
                                      "rpm": have.get("rpm")},
                             "why": "진동 스펙트럼에서 차수·베어링 성분 확인"})
            else:
                missing.append("진동 시계열(샘플 배열 + 샘플링 주파수, 가능하면 회전수)")
        if "temperature" in ent["symptoms"]:
            if have.get("readings"):
                plan.append({"tool": "temperature_trend",
                             "args": {"readings": have["readings"],
                                      "interval_min": have.get("interval_min", 10),
                                      "limit_c": have.get("limit_c", 80)},
                             "why": "온도 상승률과 임계 도달 시간 산출"})
            else:
                missing.append("온도 기록(시각별 값과 측정 간격)")
        if "current" in ent["symptoms"] or "insulation" in ent["symptoms"]:
            if have.get("phases"):
                plan.append({"tool": "current_balance", "args": {"phases": have["phases"]},
                             "why": "3상 불평형률 계산"})
            else:
                missing.append("3상 전류값(또는 절연저항 측정값)")
        if ent.get("equipment_id"):
            plan.append({"tool": "spare_parts",
                         "args": {"equipment_id": ent["equipment_id"], "keyword": ""},
                         "why": "정비에 필요한 부품 번호 확보"})
        seen, deduped = set(), []
        for step in plan:                     # one call per tool, first reason wins
            if step["tool"] in seen:
                continue
            seen.add(step["tool"])
            deduped.append(step)
        plan = deduped
        return {"plan": plan, "missing_measurements": missing,
                "trace": {"agent": self.name, "action": "plan tools",
                          "detail": {"tools": [p["tool"] for p in plan],
                                     "missing": missing}}}


class RetrieverAgent:
    name = "Retriever"

    def __init__(self, memory=None):
        self.memory = memory

    def run(self, state: dict) -> dict:
        ent = state["entities"]
        query = state["query"]
        docs, ids, kinds = [], [], []
        for f in kb.faults():          # every record is searchable: a motor can fail
            docs.append(kb.document_text(f))   # in its starter, a pump in its coupling
            ids.append(f["id"])
            kinds.append(f["equipment_kind"])
        same_kind = [k == ent["equipment_kind"] for k in kinds]

        boost = self.memory.boost(query) if self.memory is not None else {}
        base = dict(rank(query, docs, top_k=min(12, len(docs))))
        scored = []
        for i, s in base.items():
            fid = ids[i]
            raw = s * (1.25 if same_kind[i] else 1.0)   # soft preference, not a filter
            scored.append((fid, raw + boost.get(fid, 0.0), raw, boost.get(fid, 0.0)))
        scored.sort(key=lambda x: x[1], reverse=True)
        # a code supplied by the user pins its record to the top
        if ent.get("code"):
            for k, (fid, total, raw, b) in enumerate(scored):
                f = kb.fault_by_id(fid)
                if f and f["code"].upper() == ent["code"]:
                    scored.insert(0, scored.pop(k))
                    break
        candidates = []
        for fid, total, raw, b in scored[:4]:
            f = kb.fault_by_id(fid)
            candidates.append({"id": fid, "code": f["code"], "title": f["title"],
                               "severity": f["severity"], "score": round(total, 3),
                               "raw_score": round(raw, 3), "memory_boost": round(b, 3)})
        top = candidates[0] if candidates else None
        second = candidates[1]["score"] if len(candidates) > 1 else 0.0
        margin = (top["score"] - second) / top["score"] if top and top["score"] > 0 else 0.0
        confidence = round(min(0.93, 0.35 + 0.55 * margin), 2) if top else 0.0
        return {"candidates": candidates, "confidence": confidence,
                "trace": {"agent": self.name, "action": "rank fault library",
                          "detail": {"searched": len(docs), "top": top["id"] if top else None,
                                     "confidence": confidence,
                                     "memory_boost": round(boost.get(top["id"], 0.0), 3) if top else 0.0}}}


class AnalystAgent:
    name = "Analyst"

    def run(self, state: dict) -> dict:
        results, evidence, errors = [], [], []
        for step in state["plan"]:
            out = tools.call(step["tool"], **step["args"])
            out["why"] = step["why"]
            results.append(out)
            if not out["ok"]:
                errors.append({"tool": step["tool"], "error": out["error"]})
                evidence.append({"type": "tool_error", "tool": step["tool"],
                                 "text": f"{step['tool']} 실행 실패: {out['error']}"})
                continue
            evidence.append({"type": "tool", "tool": step["tool"],
                             "text": _summarise(step["tool"], out["result"]),
                             "result": out["result"]})
        return {"tool_results": results, "evidence": evidence, "tool_errors": errors,
                "trace": {"agent": self.name, "action": "execute tools",
                          "detail": {"calls": [r["tool"] for r in results],
                                     "errors": len(errors)}}}


def _summarise(tool: str, res: dict) -> str:
    if tool == "vibration_fft":
        peaks = ", ".join(f"{p['freq_hz']} Hz" + (f"({p.get('order')}X)" if p.get("order") else "")
                          for p in res.get("peaks", []))
        return f"주요 피크 {peaks}; RMS {res.get('rms')}; " + "; ".join(res.get("hints", []))
    if tool == "temperature_trend":
        return (f"현재 {res['last_c']} °C, 시간당 {res['slope_c_per_h']} °C 상승, "
                f"임계 {res['limit_c']} °C 까지 {res['hours_to_limit']} h")
    if tool == "current_balance":
        return f"평균 {res['avg_a']} A, 불평형 {res['imbalance_pct']}% → {res['verdict']}"
    if tool == "fault_code_lookup":
        return (f"코드 {res['code']} → {res['title']}" if res.get("found")
                else f"코드 {res['code']} 라이브러리 미등록")
    if tool == "spare_parts":
        return "부품: " + ", ".join(f"{k}={v}" for k, v in res.get("parts", {}).items())
    if tool == "unit_convert":
        return f"{res['value']} {res['to']}"
    return str(res)[:120]


class SafetyAgent:
    name = "Safety"

    def run(self, state: dict) -> dict:
        top = kb.fault_by_id(state["candidates"][0]["id"]) if state.get("candidates") else None
        kind = state["entities"]["equipment_kind"]
        steps: list[str] = []
        if top:
            steps = list(top["checks"]) + [top["fix"]]
        report = safety.review_steps(kind, steps)
        return {"work_plan": steps, "safety": report,
                "trace": {"agent": self.name, "action": "evaluate safety rules",
                          "detail": {"steps": len(steps), "blocked": len(report["blocked"]),
                                     "permits": len(report["permits"]),
                                     "verdict": report["verdict"]}}}


class WriterAgent:
    name = "Writer"

    def run(self, state: dict) -> dict:
        ent = state["entities"]
        top = state["candidates"][0] if state.get("candidates") else None
        saf = state["safety"]
        top_fault = kb.fault_by_id(top["id"]) if top else None

        lines = []
        if top_fault:
            lines.append(f"가장 가능성 높은 원인: {top_fault['title']} ({top['code']}).")
            lines.append("확인 순서: " + " → ".join(top_fault["checks"][:3]) + ".")
            lines.append(f"조치: {top_fault['fix']}")
        else:
            lines.append("입력만으로는 등록된 고장 유형과 일치하는 항목을 찾지 못했습니다.")

        next_steps = []
        if state.get("missing_measurements"):
            next_steps.append("추가 측정: " + ", ".join(state["missing_measurements"]))
        if saf["blocked"]:
            next_steps.append(f"차단 해제 선행조건: {saf['blocked'][0]['precondition']}")
        if saf["permits"]:
            next_steps.append("허가 확인: " + ", ".join(saf["permits"]))

        report = {
            "summary": " ".join(lines),
            "equipment": ent,
            "diagnosis": {"top": top,
                          "alternatives": state["candidates"][1:],
                          "confidence": state["confidence"],
                          "confidence_note": "BM25 점수 격차 기반 휴리스틱이며 확률이 아님"},
            "safety": {"verdict": saf["verdict"],
                       "headline": safety.near_miss_language(saf["blocked"]),
                       "permits": saf["permits"],
                       "blocked_steps": saf["blocked"],
                       "findings": saf["findings"]},
            "work_plan": state["work_plan"],
            "next_actions": next_steps,
            "evidence": state["evidence"],
            "tool_errors": state.get("tool_errors", []),
            "disclaimer": ("FaultLens는 정비 판단을 돕는 보조 도구이며 법적 안전 인증 도구가 아닙니다. "
                           "고장 라이브러리와 규칙은 이 프로토타입용으로 작성된 것으로, 실제 설비에서는 "
                           "제조사 매뉴얼·사업장 안전보건규정·자격자 판단이 우선합니다."),
        }
        return {"report": report,
                "trace": {"agent": self.name, "action": "compose report",
                          "detail": {"evidence_items": len(state["evidence"]),
                                     "verdict": saf["verdict"]}}}
