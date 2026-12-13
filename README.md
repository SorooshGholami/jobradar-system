# JobRadar System

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](jobradar/pyproject.toml)
[![TypeScript](https://img.shields.io/badge/TypeScript-5.x-3178C6?logo=typescript&logoColor=white)](jobradar-observer/package.json)
[![NestJS 11](https://img.shields.io/badge/NestJS-11-E0234E?logo=nestjs&logoColor=white)](jobradar-observer/api/package.json)
[![React 19](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)](jobradar-observer/web/package.json)
[![License: All Rights Reserved](https://img.shields.io/badge/License-All%20Rights%20Reserved-EF4444.svg)](LICENSE)

A local-first, multi-country **job intelligence pipeline** and **real-time read-only observability suite** built with **Python**, **SQLite (WAL)**, **NiceGUI / WebView2**, **NestJS**, **TypeScript**, **React (`@xyflow/react`)**, **Server-Sent Events (SSE)**, **LangChain**, and **PowerShell**.

JobRadar collects technical roles across **12 European and regional job boards** (`PL`, `NL`, `DE`, `EE`, `SE`, `IR`), deduplicates and scores them locally using deterministic rules + optional LLM evaluation (OpenAI with Gemini fallback), and pairs with a strictly read-only Pipeline Observer that streams live DAG telemetry and LLM token/cost analytics.

---

## Visual Preview

![JobRadar Panel and Observer animated walkthrough](docs/screenshots/demo-preview.gif)

<details>
<summary>High-resolution static screenshots (Observer DAG &amp; Panel Inbox)</summary>

### JobRadar Observer — Live Pipeline DAG &amp; Telemetry (`NestJS` + `React Flow` + `SSE`)
![JobRadar Observer live pipeline DAG preview](docs/screenshots/observer-pipeline.png)

### JobRadar Panel — Job Intelligence Inbox &amp; Scoring (`NiceGUI` + `WebView2`)
![JobRadar Panel job inbox preview](docs/screenshots/panel-dashboard.png)

</details>

> *All previews above were captured directly from the running applications populated with synthetic demo data.*

---

## System Architecture

![JobRadar System Architecture](docs/architecture.svg)

| Component | Stack | Role |
|---|---|---|
| [`jobradar/`](jobradar) | Python 3.11+, SQLite (WAL), Pydantic, NiceGUI, pywebview, `pytest`, `ruff` | Multi-source collector (12 boards), canonical deduplication, hybrid rule+LLM scoring, structured JSONL logging, `/proc` lockfiles, CLI exit codes `0..4`, Career Hub (IMAP scanner, Apply Kit), and Windows WebView2 desktop app with system-tray health dot. |
| [`jobradar-observer/`](jobradar-observer) | NestJS 11, TypeScript, React 19, Vite 7, `@xyflow/react`, LangChain, `Vitest` | Strictly **read-only** (`SQLITE_OPEN_READONLY`) observability companion streaming live pipeline DAG status and LLM token/cost analytics over Server-Sent Events (`/api/live`), plus a LangChain tool-calling assistant (`/api/ask`) and n8n workflow templates. |
| [`jobradar-observer/windows/watchdog/`](jobradar-observer/windows/watchdog) | PowerShell (`Watchdog.psm1`), Pester | Windows-side health watchdog probing WSL responsiveness, service `/health` endpoints, and memory/disk thresholds with automated recovery and desktop toast alerts. |

---

## Highlights

- **12 Multi-Country Sources**: `Hexjobs` (MCP), `DevITjobs` (NL/DE), `Arbeitnow` (DE), `JobTech` (SE official CC0 API), `CV.ee` (EE), `MeetFrank`, `Relocate.me`, `EURES`, `LinkedIn`, `Indeed` (JobSpy), `IranEstekhdam`, and `E-Estekhdam`.
- **Deterministic + LLM Hybrid Scoring**: Rule engine computes skill-cluster matches, language/relocation/work-mode signals, and caps before optional LLM evaluation (`OPENAI_API_KEY` primary, `GEMINI_API_KEY` fallback). The pipeline works fully offline/free with `--no-llm`.
- **Strict Read-Only Separation**: The Observer never writes to `jobradar.db` or `tracker.db`. State mutations happen exclusively in the JobRadar CLI/Panel, connected via deep links (`/?job=<id>`).
- **Operational Reliability**:
  - Process lockfiles (`/proc/<pid>` liveness checks) preventing overlapping runs.
  - Explicit CLI exit codes (`0` ok, `1` fatal, `2` partial, `3` IP-country check skipped, `4` lock held).
  - Structured JSONL logging, automated daily SQLite backups, and retention policies.
- **Privacy & Security by Default**: Both UIs bind strictly to `127.0.0.1`. All secrets and personal candidate profiles stay outside the repository (`~/.config/jobradar/`). See [SECURITY.md](SECURITY.md).

---

## Quick Start

### Prerequisites

- **Linux or WSL2 (Debian/Ubuntu)** with Python `>= 3.11`, SQLite3, and Git
- **Node.js `>= 22.13`** (for `jobradar-observer`)
- *(Optional)* Windows 10/11 for the WebView2 desktop wrapper (`jobradar_desktop`) and PowerShell Watchdog

### 1. Set Up `jobradar` (Collector + Panel)

```bash
cd jobradar
python3 -m venv .venv
.venv/bin/pip install -e ".[collector,panel,dev]"

# Initialize local config outside the repository
mkdir -p ~/.config/jobradar ~/.local/share/jobradar
cp config/config.example.yaml ~/.config/jobradar/config.yaml
cp config/profile.example.yaml ~/.config/jobradar/profile.yaml
cp .env.example ~/.config/jobradar/.env
chmod 600 ~/.config/jobradar/.env

# Run database migrations
.venv/bin/jobradar db migrate
```

Edit `~/.config/jobradar/profile.yaml` with your own skills/background and optionally add `OPENAI_API_KEY` / `GEMINI_API_KEY` to `~/.config/jobradar/.env`.

```bash
# Run a rule-only collection pass (no API key required)
.venv/bin/jobradar run --no-llm

# Start the local web panel on http://127.0.0.1:8765
.venv/bin/jobradar-panel
```

### 2. Set Up `jobradar-observer` (Live DAG & Telemetry)

```bash
cd ../jobradar-observer
npm install
npm run build
npm start
```

Open **`http://127.0.0.1:8770`** to view the live pipeline DAG, run history, and LLM cost analytics.

---

## Running Tests

```bash
# Python unit & integration tests + linter (jobradar)
cd jobradar
.venv/bin/pytest
.venv/bin/ruff check src tests

# TypeScript typecheck + Vitest suites (jobradar-observer API & Web)
cd ../jobradar-observer
npm run typecheck
npm test
```

---

## Repository Layout

```text
jobradar-system/
├── docs/
│   ├── architecture.svg             # System architecture overview
│   └── screenshots/                 # Live UI previews (synthetic data)
├── jobradar/
│   ├── config/                      # config.example.yaml & profile.example.yaml
│   ├── src/
│   │   ├── jobradar/                # Collector, 12 sources, rules, scoring, DB, CLI
│   │   ├── jobradar_panel/          # NiceGUI web panel & Career Hub
│   │   └── jobradar_desktop/        # Windows WebView2 window + system-tray dot
│   ├── tests/                       # pytest suite (collector, rules, scoring, panel, desktop)
│   └── windows/                     # Task Scheduler & desktop app PowerShell scripts
├── jobradar-observer/
│   ├── api/                         # NestJS 11 read-only API, SSE stream, LangChain Ask
│   ├── web/                         # React 19 + Vite 7 + @xyflow/react DAG UI
│   ├── n8n/                         # Optional alert workflow templates
│   └── windows/watchdog/            # PowerShell WSL/service health watchdog + Pester tests
├── LICENSE                          # All Rights Reserved (Proprietary)
├── SECURITY.md                      # Security & privacy posture
└── README.md
```

---

## Further Documentation

- [JobRadar Setup & CLI Reference](jobradar/README.md)
- [JobRadar Daily Operations & Troubleshooting](jobradar/USAGE.md)
- [JobRadar Observer API & Architecture](jobradar-observer/README.md)
- [Windows Health Watchdog](jobradar-observer/windows/watchdog/README.md)

## License

**All Rights Reserved** — Copyright © 2026 Soroosh Gholami. This repository is published for viewing and portfolio evaluation only; copying, modifying, redistributing, or using the code without prior written permission is prohibited. See [LICENSE](LICENSE).
