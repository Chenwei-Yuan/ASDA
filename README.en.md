# ASDA — Array Sensing Design Agent

> An engineering agent for array-sensing acquisition boards (resistive tactile arrays, sensor matrices).
>
> Entry for JLCEDA "AI-driven Hardware Development Tool Ecosystem Warm-up Competition", track: AI Agent.
> Competition hashtag: `#嘉立创EDA AI生态热身赛`

![CI](https://github.com/Chenwei-Yuan/ASDA/actions/workflows/ci.yml/badge.svg)
![version](https://img.shields.io/badge/version-V0.7.0-blue)
![license](https://img.shields.io/badge/license-MIT-green)

![16x16 array board routed inside JLCEDA Pro](docs/images/hero_16x16_pcb.png)

*16×16 tactile array board produced by ASDA inside JLCEDA Pro: 65×45 mm, two layers, 635 traces / 125 vias, all 45 nets single-island, DRC 0 violations, reopen-consistent (real run, `specs/16x16_nano.yaml`).*

The Chinese README is the authoritative document: [README.md](README.md). This page is a short English summary for reviewers who do not read Chinese.

## What it does

ASDA turns an array specification (N×M, host board, outline, connector constraints) into an editable JLCEDA Pro project, then proves the result instead of claiming it:

1. **Spec validation** — array size, host, outline, layer count, connector gender.
2. **Electrical planning** — multiplexer count, address/enable assignment, divider network, decoupling, connector pinout.
3. **Real EDA execution** — create schematic, place parts, wire, lay out, auto-route inside the editor.
4. **Independent acceptance** — netlist diff against the plan, schematic and PCB DRC, copper connectivity per net, and a fresh-session reopen comparison.

Four acceptance gates: **netlist zero-diff → DRC 0 → every net single-island → independent reopen matches**. "Generated successfully" is never treated as "verified".

## Three runnable cases

| Case | Spec | CD4051 | Outline | Traces / vias | Nets single-island |
|---|---|---:|---|---:|---|
| T1 | [4×4](specs/04x04_nano.yaml) | 2 | 45×30 mm | 214 / 21 | 17 / 17 |
| T2 | [8×8](specs/08x08_nano.yaml) | 2 | 50×35 mm | 271 / 36 | 25 / 25 |
| T3 | [16×16](specs/16x16_nano.yaml) | 4 | 65×45 mm | 635 / 125 | 45 / 45 |

All three: 0 unrouted nets, PCB DRC 0 violations, reopen-consistent.

## Quick start (offline)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m pytest -q      # 236 passed, 6 skipped without an EDA session
```

Real EDA runs need an installed JLCEDA Pro CLI; see [README.md §6](README.md) and [ACCEPTANCE.md](ACCEPTANCE.md).

```powershell
.\scripts\lceda.ps1 -Arguments @('run-all','--backend','native_cli','--headless','--pcb','--route','--reopen')
```

## Model usage boundary

The default path is deterministic rule parsing. An optional LLM interface only parses a natural-language requirement into the same restricted spec; every design decision still goes through the same deterministic engine and the same four gates. Paid model calls are gated by budget and preflight checks and are never enabled by default. See [docs/llm_evaluation.md](docs/llm_evaluation.md).

## Scope and non-goals

- Supported: Arduino Nano + CD4051 readout for 4×4 / 8×8 / 16×16, two-layer boards.
- Not supported yet: STM32 adaptation, arbitrary circuits, multi-board systems, fabrication release.
- No fabrication files, no ordering, no flashing are produced or performed by this repository.
- A clean DRC is not a manufacturability guarantee.

## Repository layout

```text
src/arrayboard/   spec, planner, lceda, eprj3, execution, domain, pcb, route, netlist, archive
specs/            three frozen Nano cases
tests/            offline regression (real EDA cases skip when no session)
docs/             architecture, LLM evaluation, images
ACCEPTANCE.md     G01–G10 acceptance table
```

## License

MIT. Third-party notices: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
