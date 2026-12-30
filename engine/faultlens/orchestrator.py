"""Orchestrator: runs the agents in order, owns the trace, retries and memory.

Why a hand-written orchestrator rather than a framework: the pipeline has to be
auditable end to end (which rule blocked which step, which measurement produced
which number), it has to run with no API key and no network, and it has to fail
soft. A framework would hide exactly the part that matters for a maintenance
tool — the evidence path.

Order
-----
Intake -> Planner -> Retriever -> Analyst -> Safety -> Writer

* Retriever runs *before* Analyst because the tool plan is cheap to build but the
  candidate list decides which steps will later be safety-checked.
* A failure inside one agent is captured in the trace and the run continues with a
  degraded report instead of raising.
* Every run is written to case memory (SQLite) so a later ``feedback`` call can
  mark the diagnosis confirmed or wrong, which changes future retrieval.

``llm`` is an optional hook: when a caller passes an adapter (see ``llm.py``) it can
rewrite the summary and suggest extra tools, but it can never bypass the safety
gate — the verdict is computed before the writer runs and is written verbatim.
"""

from __future__ import annotations

import copy
import time

from .agents import (AnalystAgent, IntakeAgent, PlannerAgent, RetrieverAgent,
                     SafetyAgent, WriterAgent)
from .memory import CaseMemory


class Orchestrator:
    def __init__(self, memory: CaseMemory | None = None, llm=None, remember: bool = True):
        self.memory = memory if memory is not None else CaseMemory()
        self.llm = llm
        self.remember = remember
        self.agents = [IntakeAgent(), PlannerAgent(), RetrieverAgent(self.memory),
                       AnalystAgent(), SafetyAgent(), WriterAgent()]

    # The only report keys an LLM adapter may change. Everything else is the
    # deterministic decision (safety verdict, diagnosis, evidence, work plan) and
    # is restored from a snapshot taken before the adapter is called.
    PROSE_KEYS = ("summary", "summary_model", "model", "model_notes")

    def _prose_only(self, report: dict, query: str) -> dict:
        """Run the optional LLM adapter over a snapshot and keep its prose only.

        An adapter is third-party code: it may return a modified copy or mutate the
        report in place. Neither can change the safety verdict or the evidence that
        the Safety agent produced.
        """
        snapshot = copy.deepcopy(report)
        try:
            candidate = self.llm.enhance(report, query)
        except Exception:
            return snapshot
        if not isinstance(candidate, dict):
            return snapshot
        out = snapshot
        for key in self.PROSE_KEYS:
            if key in candidate:
                out[key] = candidate[key]
        return out

    def run(self, query: str, measurements: dict | None = None) -> dict:
        state: dict = {"query": query, "measurements": measurements or {}, "trace": []}
        t0 = time.perf_counter()
        for agent in self.agents:
            step_t0 = time.perf_counter()
            try:
                patch = agent.run(state)
            except Exception as exc:  # degrade, do not crash
                state["trace"].append({"agent": agent.name, "action": "FAILED",
                                       "detail": str(exc),
                                       "ms": round((time.perf_counter() - step_t0) * 1000, 2)})
                if agent.name == "Writer":
                    raise
                continue
            trace = patch.pop("trace", None)
            state.update(patch)
            if trace:
                trace["ms"] = round((time.perf_counter() - step_t0) * 1000, 2)
                state["trace"].append(trace)

        report = state["report"]
        if self.llm is not None:
            report = self._prose_only(report, query)
        report["trace"] = state["trace"]
        report["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        report["system"] = {"agents": [a.name for a in self.agents],
                            "tools": sorted({e["tool"] for e in report["evidence"]
                                             if e["type"] == "tool"}),
                            "rules_evaluated": state["safety"]["rules_evaluated"]}

        if self.remember:
            case_id = self.memory.add_case(
                query, report["equipment"]["equipment_id"],
                report["diagnosis"]["top"]["id"] if report["diagnosis"]["top"] else None,
                report["safety"]["permits"], len(report["safety"]["blocked_steps"]),
                report["safety"]["verdict"])
            report["case_id"] = case_id
        return report
