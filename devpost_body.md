**TL;DR —** A technician types a Korean shop-floor complaint (or English with a fault code); FaultLens parses it, plans which tools to run and which measurements are missing, retrieves candidate faults with BM25 over a 32-record library, computes on real data (FFT with order/BPFO hints, temperature slope and time-to-limit, 3-phase imbalance, unit conversion, spare parts), then a deterministic 11-rule safety gate can **STOP_AND_HOLD** with the rule id and precondition (e.g. SR-01 lockout before a bearing replacement). Six agents, a hand-written orchestrator, no framework. 22 tests pass; on 26 self-authored scenarios top-1 is 0.962, top-3 1.000 and safety-gate accuracy 1.000. Runs offline on Flask + numpy. **Live demo (runs the same Python package in your browser, no server): https://parkhaeyong78-faultlens.static.hf.space/** — the first screen is a real diagnosis: STOP_AND_HOLD under SR-01. Walkthrough video: 2:25.

## Inspiration

I study mechanical engineering and hold an industrial-safety technician certificate, so the first AI tools I tried in maintenance all failed the same way: they answered confidently and had no idea whether the answer was *allowed*. "Replace the bearing" is a good diagnosis and a dangerous instruction when the motor is still energised.

FaultLens is the tool I wanted on the shop floor: it may be wrong, but it must be traceable, and it must never wave through a job that needs a lockout.

## Live demo — the real pipeline, in your browser

**https://parkhaeyong78-faultlens.static.hf.space/** (Hugging Face Space page: https://huggingface.co/spaces/parkhaeyong78/faultlens)

The page loads the repository's *own* Python package (`faultlens/` + `data/`, unedited) into Pyodide (CPython 3.12 → WebAssembly, NumPy) and calls the same `Orchestrator` the Flask app calls. No server, no API key, no network calls after the page loads; the SQLite case memory lives in the browser tab.

- On load it runs one real diagnosis by itself (M-204 bearing, the same 2,048-sample vibration series as the video): **STOP_AND_HOLD**, rule **SR-01**, peak **30.0 Hz (1.01X)**, **RMS 0.3553**, case #7 — ready in a few seconds on a warm cache (2.5 s measured locally); up to ~20 s on a first cold load.
- Three presets cover the other equipment classes: `AHU-05` coil → `PROCEED_WITH_PERMITS` (SDS + PPE, no hold), `P-101` cavitation → `STOP_AND_HOLD`, `PNL-02` earth-leakage trips with a 3-phase current measurement → imbalance tool.
- The complaint and measurement boxes are editable, so any query the Flask workbench accepts can be tried here too ("Confirmed / Wrong" updates the same case memory).
- The pipeline writes Korean reports (its primary output for shop-floor technicians); `webdemo/i18n_en.json` maps those strings to English for this page and `python webdemo/check_i18n.py` checks that every fault title, check, fix and safety-rule string has an English entry.
- If the Pyodide CDN is blocked, the page says so and points to the local Flask run below and the video. Page source: `webdemo/` in the repository.

## What it does

A technician types a complaint in Korean industrial shorthand (or English with a fault code). FaultLens:

1. **parses** the asset id, fault code and symptoms,
2. **plans** which tools are worth running and which measurements are *missing* (it never invents a number),
3. **retrieves** candidate faults with BM25 over a 32-record fault library, boosted by confirmed past cases it has stored,
4. **computes** on real data — FFT with order/BPFO hints, temperature slope and time-to-limit, 3-phase imbalance, unit conversion, spare-part lookup,
5. **checks every proposed work step against 11 safety rules** — energy isolation, live electrical work, pressure release, confined space, hot work, conveyor start-prevention, chemical handling — and returns STOP_AND_HOLD with the rule id and the precondition that must be met,
6. **writes** a report with citations, permits, blocked steps, next actions and a full agent trace.

## How it is built

```
Intake -> Planner -> Retriever -> Analyst -> Safety gate -> Writer
```

Six agents with disjoint responsibilities, orchestrated by a hand-written loop that owns ordering, timing, error capture and the trace. No agent framework: the evidence path is the product, so it stays in the open.

- **Tools** are pure functions with declared parameters; failures become data (`{"ok": false, "error": ...}`) and appear in the report instead of crashing it.
- **The safety gate is not a model.** It is a rule engine over `safety_rules.json` that matches equipment kind + action keywords, and it can veto. The orchestrator runs it before the writer, and the writer copies the verdict verbatim.
- **The LLM adapter is fenced to prose.** The orchestrator snapshots the report before the optional adapter is called and takes only `summary` / `summary_model` / `model` / `model_notes` from its return; the safety verdict, diagnosis, evidence and work plan come from the snapshot. A test injects a hostile adapter that both returns a flipped verdict and mutates the report in place — the verdict still comes out STOP_AND_HOLD, with the same safety block, diagnosis, work plan and evidence as a run with no adapter.
- **Memory** is SQLite: every run is stored, a technician can mark it confirmed or wrong, and confirmed cases add a bounded retrieval bonus (≤ 0.35) for the same fault. That is the learning loop — small, explainable, and reversible.
- **The LLM is optional.** The default configuration is fully offline. When configured (`FAULTLENS_LLM=openai`), the adapter may rewrite the summary only.
- **The live page is a thin shell.** `webdemo/build_site.py` copies the package and data untouched into a static site; `webdemo/app.js` only renders the report in English. There is no second implementation of the pipeline.

Stack: Python 3.12, Flask (BSD-3), numpy (BSD-3), SQLite (local app); Pyodide 0.26.4 (MPL-2.0) + WebAssembly (live page). No build step, two Python dependencies. The 32 fault records, 7-asset register, 11 safety rules and 26 scenarios were written for this project; no third-party code, dataset, model weights or prompt template was copied into the repository (a credits table is in the README).

## Measured results

Run `python -m scripts.eval` (26 labelled scenarios, `results/eval.json`):

| metric | value |
|---|---|
| top-1 diagnosis | 0.962 (25/26) |
| top-3 diagnosis | 1.000 |
| safety-gate decision accuracy | 1.000 (26/26) |
| expected permit present | 1.000 (26/26) |
| tool ran where measurements were supplied | 4/4 scenarios (the published metric, which only counts the 2 scenarios with a declared expected tool, is 2/2 = 1.000) |
| latency p50 / p95 | 3.8 ms / 5.6 ms (checked-in run; re-runs on the same machine: 2.9–3.8 / 3.5–5.6 ms) |
| tests | 22 passing |

Scope, stated plainly: these scenarios were written against the bundled fault library, so they validate the pipeline rather than real diagnostic accuracy, and the safety rules are this repository's own, not a plant's permit system. The one top-1 miss is kept in the table — an AHU belt-slip complaint returns "filter loading" — and it is a retrieval failure, not a safety failure.

**Baseline and sensitivity** (measured on the same 26 scenarios): removing the Korean-bigram tokenizer drops top-1 from 25/26 (0.962) to 21/26 (0.808) and top-3 to 24/26. A plain keyword-overlap baseline scores 24/26 (0.923) and Jaccard 25/26 (0.962), so on this set BM25 does not beat simple overlap — the gain here is the Korean tokenization, not BM25 itself. The same-kind boost (×1.25) and the seeded case-memory boost do not change the 26-scenario score. Wilson 95% intervals: top-1 25/26 → 0.81–0.99; safety gate 26/26 → lower bound 0.87. The sample is 26 self-authored scenarios; read 1.000 as "no miss in 26", not as proof.

What this project does establish is the architecture around the diagnosis — a deterministic veto that an adapter cannot rewrite, citations for every number, and an audit trail — and that part is fully implemented and tested.

## Limitations and what was not tested

| limit | what that means |
|---|---|
| 26 self-authored scenarios, 1 of 1 author | a pipeline test, not a diagnostic-accuracy claim (interval above: 0.81–0.99 on 25/26) |
| rules are this repository's 11 rules | not a plant's permit taxonomy or a legal standard; a site's own rules/register would be loaded as data |
| no plant trial | every number comes from bundled or supplied synthetic measurements; no real machine was tested |
| latency on one machine | 3.8 / 5.6 ms p50 / p95 is a local Python measurement, not a network service |
| live demo needs one CDN | Pyodide + NumPy load from cdn.jsdelivr.net; if blocked, run the Flask app locally |
| LLM path is optional, off by default | the hosted adapter makes one OpenAI call to rewrite the summary; it is a seam, not a measured gain |

## How this maps to the judging rubric

| criterion | what is in the build | where to check it |
|---|---|---|
| Technical architecture & engineering depth (35%) | hand-written orchestrator over six single-purpose agents; tools as pure functions with error-as-data; deterministic 11-rule gate before the writer; LLM adapter fenced to prose by snapshot + whitelist; SQLite case memory; 22 tests; 26-scenario eval with baselines and ablation | `faultlens/orchestrator.py`, `agents.py`, `safety.py`, `tests/test_faultlens.py`, `results/eval.json` |
| Innovation & originality (25%) | a safety verdict a model cannot rewrite: deterministic veto, rule id + precondition on every blocked step, provenance for every number; offline-first | hostile-adapter test; live demo (`STOP AND HOLD · SR-01`) |
| Real-world utility & scalability (25%) | the workflow a technician actually follows (complaint → diagnosis → permit → blocked step → next action); KB, rules, equipment and parts are data files, so a site's own register and permit taxonomy drop in | `data/safety_rules.json`, `data/equipment.json`, `docs/JUDGE_GUIDE.md` |
| Execution & demo clarity (15%) | live in-browser demo, 2:25 walkthrough, judge guide, workbench screenshot, two-page PDF; the repository runs offline in one command | live demo, video, `docs/JUDGE_GUIDE.md` |

## How to verify in 2 minutes

1. **Live demo (10 seconds)** — open https://parkhaeyong78-faultlens.static.hf.space/: the first diagnosis renders by itself (M-204 bearing → `STOP AND HOLD`, rule `SR-01`, 30.0 Hz (1.01X), RMS 0.3553). Click the `AHU-05` preset → `PERMITS REQUIRED` (SDS + PPE, no blocked step); edit the complaint and press "Run diagnosis".
2. **Run the tests** — `pip install -r requirements.txt` then `python -m unittest discover -s tests -v` → `Ran 22 tests ... OK` (one of them is the hostile-adapter test above).
3. **Run the evaluation** — `python -m scripts.eval` → the 26-row table and `results/eval.json`.
4. **Open the Flask workbench locally** — `python -m faultlens.app` → http://127.0.0.1:7860, then paste `M-204 motor: high-frequency vibration and noise; bearing temperature 78 C. Fault code M-VB-07.` with any 2048-sample vibration array (`fs: 2048, rpm: 1775`) → `STOP_AND_HOLD`, permit LOTO, rule SR-01, six-row trace.
5. **Video (2:25, recorded from the live app)** — https://youtu.be/CrHqQMgwBtE · live diagnosis 0:40–1:11 · gate comparison 1:11–1:27 · case memory 1:27–1:40 · tests & evaluation 1:40–2:01.
6. **Judge guide and screenshot** — `docs/JUDGE_GUIDE.md` and `docs/screenshot.png` in the repository; the repository root also has a two-page English summary PDF.

## Inspectable build

The public repository is the complete, runnable application. It starts as a single Flask process (`python -m faultlens.app`, `http://127.0.0.1:7860`) with no API key, no model download and no GPU; the same repository contains the 32-fault knowledge base, 11 safety rules, 22 tests and the 26-scenario evaluation harness, plus `webdemo/` — the source of the live page. Every capability described above is implemented and exercised by the test suite and the evaluation script; no slide, mock-up or wrapper around a single prompt is involved.

- Live demo (browser, Pyodide): https://parkhaeyong78-faultlens.static.hf.space/
- Repository: https://gitlab.com/godyd8486/faultlens
- Walkthrough video (Unlisted, 2:25): https://youtu.be/CrHqQMgwBtE
- Judge guide: https://gitlab.com/godyd8486/faultlens/-/raw/main/docs/JUDGE_GUIDE.md
- Workbench screenshot: https://gitlab.com/godyd8486/faultlens/-/raw/main/docs/screenshot.png
- Two-page summary PDF: repository root (`FaultLens_*_Summary.pdf`)

## What is next

- Ingest the site's own permit taxonomy and equipment register instead of the bundled sample (the rule format already supports it).
- Add a photo path: nameplate OCR for the asset id, thermal image for panel temperature, fed to the same tools.
- Multi-technician handover: the case store already records who confirmed what; a shift view is a query away.

## Built with

python, flask, numpy, sqlite, bm25 (hand-written), rule engine (hand-written), pyodide, webassembly
