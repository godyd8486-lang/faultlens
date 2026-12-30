"""Tool layer: the only place where FaultLens computes something.

Every tool is a plain function with a declared parameter list, a return value that
is JSON-serialisable, and no side effects. The orchestrator records each call in
the trace (name, arguments, result, milliseconds, error), so a report can always
be traced back to the measurement that produced it.

Six tools:

``fault_code_lookup``    code -> fault record
``vibration_fft``        time-domain samples -> spectral peaks, orders, bearing hints
``temperature_trend``    readings -> slope/h, projected rise, threshold check
``current_balance``      3-phase currents -> imbalance percentage (NEMA definition)
``unit_convert``         engineering unit conversion
``spare_parts``          equipment id + keyword -> part numbers
"""

from __future__ import annotations

import math
import time

import numpy as np

from . import kb

REGISTRY: dict[str, dict] = {}


def tool(name: str, description: str, params: list[str]):
    def deco(fn):
        REGISTRY[name] = {"name": name, "description": description, "params": params, "fn": fn}
        return fn
    return deco


def call(name: str, **kwargs) -> dict:
    """Execute a tool and always return a dict (errors become data, not exceptions)."""
    t0 = time.perf_counter()
    entry = REGISTRY.get(name)
    if entry is None:
        return {"ok": False, "error": f"unknown tool: {name}", "ms": 0.0, "tool": name}
    missing = [p for p in entry["params"] if p not in kwargs]
    if missing:
        return {"ok": False, "error": f"missing parameters: {missing}", "ms": 0.0, "tool": name}
    try:
        out = entry["fn"](**{k: v for k, v in kwargs.items() if k in entry["params"]})
        return {"ok": True, "tool": name, "args": {k: kwargs[k] for k in entry["params"]},
                "result": out, "ms": round((time.perf_counter() - t0) * 1000, 2)}
    except Exception as exc:  # a bad measurement must not take the pipeline down
        return {"ok": False, "tool": name, "error": f"{type(exc).__name__}: {exc}",
                "args": {k: kwargs[k] for k in entry["params"]},
                "ms": round((time.perf_counter() - t0) * 1000, 2)}


# --------------------------------------------------------------------------- #
@tool("fault_code_lookup", "설비 고장 코드로 고장 라이브러리를 조회한다.", ["code"])
def fault_code_lookup(code: str) -> dict:
    f = kb.fault_by_code(code)
    if f is None:
        return {"found": False, "code": code}
    return {"found": True, "id": f["id"], "code": f["code"], "title": f["title"],
            "causes": f["causes"], "severity": f["severity"]}


@tool("vibration_fft", "진동 시계열을 FFT로 분해해 주요 주파수와 차수(order)를 구한다.",
      ["samples", "fs", "rpm"])
def vibration_fft(samples: list[float], fs: float, rpm: float | None = None) -> dict:
    x = np.asarray(samples, dtype=float)
    if x.size < 32:
        raise ValueError("need at least 32 samples")
    if not np.all(np.isfinite(x)):
        raise ValueError("samples contain NaN/Inf")
    fs = float(fs)
    if fs <= 0:
        raise ValueError("sampling rate must be positive")
    x = x - x.mean()
    win = np.hanning(x.size)
    spec = np.abs(np.fft.rfft(x * win))
    freqs = np.fft.rfftfreq(x.size, d=1.0 / fs)
    # ignore the DC bin and the first two bins (windowing leakage)
    spec[:3] = 0.0
    if spec.max() <= 0:
        raise ValueError("flat signal")
    peak = float(spec.max())
    # local maxima above 25% of the tallest peak
    idx = [i for i in range(1, len(spec) - 1)
           if spec[i] >= spec[i - 1] and spec[i] >= spec[i + 1] and spec[i] > 0.25 * peak]
    idx = sorted(idx, key=lambda i: spec[i], reverse=True)[:3]
    peaks = []
    for i in idx:
        item = {"freq_hz": round(float(freqs[i]), 2), "amplitude": round(float(spec[i] / peak), 3)}
        if rpm:
            item["order"] = round(float(freqs[i]) / (float(rpm) / 60.0), 2)
        peaks.append(item)
    hints = []
    if rpm:
        f1 = float(rpm) / 60.0
        near = lambda target, p: abs(p["freq_hz"] - target) <= 0.08 * target  # noqa: E731
        if any(near(f1, p) for p in peaks):
            hints.append("1X 우세 → 불평형·정렬·축휨 계열 가능성")
        if any(near(2 * f1, p) for p in peaks):
            hints.append("2X 성분 → 정렬 불량·커플링 마모 가능성")
        bpfo = 3.05 * f1  # 6312급 베어링(8볼) 근사 계수
        if any(abs(p["freq_hz"] / bpfo - round(p["freq_hz"] / bpfo)) < 0.06 for p in peaks):
            hints.append("BPFO 근사 배수 → 구름베어링 외륜 결함 가능성")
    return {"n": int(x.size), "fs": fs, "rpm": rpm, "peaks": peaks, "hints": hints,
            "rms": round(float(np.sqrt(np.mean(x ** 2))), 4)}


@tool("temperature_trend", "온도 기록으로 시간당 상승률과 임계 도달 시간을 계산한다.",
      ["readings", "interval_min", "limit_c"])
def temperature_trend(readings: list[float], interval_min: float, limit_c: float = 80.0) -> dict:
    y = np.asarray(readings, dtype=float)
    if y.size < 3:
        raise ValueError("need at least 3 readings")
    if interval_min <= 0:
        raise ValueError("interval must be positive")
    t = np.arange(y.size) * float(interval_min) / 60.0  # hours
    slope = float(np.polyfit(t, y, 1)[0])
    last = float(y[-1])
    eta = None
    if slope > 1e-6 and last < limit_c:
        eta = round((limit_c - last) / slope, 2)
    return {"last_c": round(last, 2), "slope_c_per_h": round(slope, 2),
            "limit_c": limit_c, "exceeded": last >= limit_c,
            "hours_to_limit": eta,
            "trend": "rising" if slope > 0.5 else ("flat" if abs(slope) <= 0.5 else "falling")}


@tool("current_balance", "3상 전류 불평형률을 계산한다(NEMA 정의).", ["phases"])
def current_balance(phases: list[float]) -> dict:
    p = np.asarray(phases, dtype=float)
    if p.size != 3:
        raise ValueError("three phase currents required")
    if np.any(p <= 0):
        raise ValueError("phase currents must be positive")
    avg = float(p.mean())
    imbalance = float(np.max(np.abs(p - avg)) / avg * 100.0)
    if imbalance > 5.0:
        verdict = "정지·점검 (5% 초과)"
    elif imbalance > 2.0:
        verdict = "주의 (2% 초과)"
    else:
        verdict = "정상 범위"
    return {"avg_a": round(avg, 2), "imbalance_pct": round(imbalance, 2), "verdict": verdict}


_UNITS = {
    "bar": {"kpa": 100.0, "psi": 14.5038, "mpa": 0.1},
    "kpa": {"bar": 0.01, "psi": 0.145038, "mpa": 0.001},
    "psi": {"bar": 0.0689476, "kpa": 6.89476, "mpa": 0.00689476},
    "mpa": {"bar": 10.0, "kpa": 1000.0, "psi": 145.038},
    "kw": {"hp": 1.34102, "w": 1000.0},
    "hp": {"kw": 0.7457, "w": 745.7},
    "m3h": {"lpm": 16.6667, "m3s": 0.000277778},
    "lpm": {"m3h": 0.06, "m3s": 1.66667e-05},
    "c": {"f": None},
    "f": {"c": None},
}


@tool("unit_convert", "공학 단위 변환 (bar/kPa/psi, kW/hp, m3/h/lpm, °C/°F).",
      ["value", "from_unit", "to_unit"])
def unit_convert(value: float, from_unit: str, to_unit: str) -> dict:
    a, b = from_unit.strip().lower(), to_unit.strip().lower()
    if a == b:
        return {"value": float(value), "from": a, "to": b}
    if a not in _UNITS or b not in _UNITS.get(a, {}):
        raise ValueError(f"unsupported conversion {a}->{b}")
    if a == "c" and b == "f":
        out = float(value) * 9 / 5 + 32
    elif a == "f" and b == "c":
        out = (float(value) - 32) * 5 / 9
    else:
        out = float(value) * _UNITS[a][b]
    return {"value": round(out, 4), "from": a, "to": b}


@tool("spare_parts", "설비 ID와 부품 키워드로 보유 부품 번호를 찾는다.",
      ["equipment_id"])
def spare_parts(equipment_id: str, keyword: str = "") -> dict:
    eq = kb.equipment_by_id(equipment_id)
    if eq is None:
        return {"found": False, "equipment_id": equipment_id}
    parts = eq.get("parts", {})
    if keyword:
        parts = {k: v for k, v in parts.items() if keyword.lower() in k.lower() or keyword in v}
    return {"found": bool(parts), "equipment_id": eq["id"], "parts": parts}


def catalogue() -> list[dict]:
    return [{"name": t["name"], "description": t["description"], "params": t["params"]}
            for t in REGISTRY.values()]


def _unused(_: float) -> float:  # pragma: no cover - keeps math import meaningful
    return math.sqrt(_)
