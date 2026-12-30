"""Browser glue for the static live demo (Pyodide).

The live page at https://godyd8486.gitlab.io/faultlens/ mounts the repository's
own ``faultlens`` package and ``data`` folder into Pyodide's in-memory file
system and calls the functions below. Nothing here re-implements the pipeline:
``diagnose`` calls the same ``Orchestrator`` the Flask app calls.

Paths are relative to the Pyodide file system, where the build script's output
is written to ``/home/pyodide/app/``.
"""
import json
import sys

sys.path.insert(0, "/home/pyodide/app/engine")

import numpy as np  # noqa: E402  (provided by Pyodide's numpy package)

from faultlens import kb  # noqa: E402
from faultlens.memory import CaseMemory, seed  # noqa: E402
from faultlens.orchestrator import Orchestrator  # noqa: E402

_mem = CaseMemory("/home/pyodide/app/faultlens.db")
if _mem.count() == 0 and kb.seed_cases():
    seed(_mem, kb.seed_cases())
_ORCH = Orchestrator(memory=_mem, llm=None)


def overview() -> str:
    return json.dumps({"equipment": len(kb.equipment()), "faults": len(kb.faults()),
                       "safety_rules": len(kb.safety_rules()), "memory": _mem.stats()})


def faults_json() -> str:
    return json.dumps(kb.faults(), ensure_ascii=False)


def demo_measurements() -> str:
    """The 2,048-sample vibration series used in the walkthrough video."""
    n = 2048
    samples = (0.5 * np.sin(2 * np.pi * 29.58 * np.arange(n) / float(n))
               + 0.05 * np.random.default_rng(3).normal(size=n)).tolist()
    return json.dumps({"samples": samples, "fs": 2048, "rpm": 1775})


def diagnose(query: str, measurements_json: str) -> str:
    q = (query or "").strip()
    if not q:
        return json.dumps({"error": "query is required"})
    try:
        m = json.loads(measurements_json) if (measurements_json or "").strip() else {}
        if not isinstance(m, dict):
            return json.dumps({"error": "measurements must be a JSON object"})
    except Exception as exc:
        return json.dumps({"error": "measurements is not valid JSON: %s" % exc})
    return json.dumps(_ORCH.run(q[:2000], m), ensure_ascii=False)


def feedback(case_id: int, outcome: str) -> str:
    try:
        ok = _mem.feedback(int(case_id), outcome, "")
    except Exception as exc:
        return json.dumps({"ok": False, "error": str(exc)})
    return json.dumps({"ok": ok, "stats": _mem.stats()})
