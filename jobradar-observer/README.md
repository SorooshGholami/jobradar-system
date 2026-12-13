# JobRadar Observer

Read-only observability and analytics companion for [JobRadar](../jobradar). Built with **NestJS 11**, **TypeScript**, **React 19**, **Vite 7**, and **React Flow (`@xyflow/react`)**.

It opens JobRadar's SQLite WAL databases in strict read-only mode (`SQLITE_OPEN_READONLY`), tails structured JSONL logs and process lockfiles, and streams live pipeline telemetry to the browser over **Server-Sent Events (SSE)**.

## Key Features

- **Live Pipeline DAG (`@xyflow/react`)**: Interactive dark-mode visual map of every collection source, deduplication, rule filter, LLM analysis, and inbox stage with real-time edge metrics and status indicators.
- **Zero-Write Safety**: Never modifies `jobradar.db` or `tracker.db` — opens databases read-only and deep-links to the JobRadar Panel (`http://127.0.0.1:8765/?job=<id>`) for state mutations.
- **Server-Sent Events (`/api/live`)**: Pushes run state transitions, per-source progress, and lockfile changes to the UI without polling storms.
- **LLM Token & Cost Analytics (`/api/costs`)**: Tracks prompt/completion token usage, USD cost per run/day/model, and remaining credit burn-rate estimates.
- **LangChain Query Assistant (`/api/ask`)**: Tool-calling assistant (`@langchain/core`, `@langchain/openai`) over read-only JobRadar data (roles, applications, profile, runs, and costs) with configurable daily question and spend caps.
- **Apply Kit Generator (`/api/apply`)**: Structured job-specific preparation helper combining candidate `profile.yaml` with posting requirements.
- **Windows WSL Health Watchdog (`windows/watchdog/`)**: PowerShell module (`Watchdog.psm1`) with Pester tests that monitors WSL responsiveness, service health endpoints, memory/disk thresholds, and performs automated recovery with desktop toast alerts.

## Architecture & Security

- **Localhost-only binding**: Listens strictly on `127.0.0.1:8770`.
- **Read-only SQLite access**: Uses `SQLITE_OPEN_READONLY` on WAL databases; zero schema or row writes.
- **No committed secrets**: API keys and optional alert credentials live exclusively outside the repository under `~/.config/jobradar/.env` and `~/.config/jobradar-observer/` with `0600` permissions.

## Requirements

- Node.js `>= 22.13`
- npm workspaces (`api` + `web`)
- An initialized JobRadar data directory (`~/.local/share/jobradar`)

## Setup & Run

```bash
cd jobradar-observer
npm install
npm run build
npm start
```

Open `http://127.0.0.1:8770` in your browser.

### Development & Testing

```bash
# Typecheck both API and Web workspaces
npm run typecheck

# Run Vitest unit & integration test suites (API + Web)
npm test
```

## Main API Endpoints

| Endpoint | Method | Description |
|---|---|---|
| `/api/health` | `GET` | Service liveness & JobRadar DB connectivity |
| `/api/overview` | `GET` | High-level run status, daily schedule state, and counts |
| `/api/live` | `GET` | Server-Sent Events (SSE) stream for live pipeline updates |
| `/api/runs` | `GET` | Recent pipeline runs with status and metrics |
| `/api/runs/:id/pipeline` | `GET` | Full DAG nodes & edges for a specific run |
| `/api/costs` | `GET` | Token usage, daily spend, and credit pace analytics |
| `/api/ask` | `POST` | LangChain tool-calling assistant (read-only) |
| `/api/reminders` | `GET` | Application follow-ups and closing-soon roles |
| `/api/digest` | `GET` | Weekly summary payload |

## Optional n8n & Watchdog Automation

- **n8n workflows (`n8n/workflows/`)**: Exported JSON templates (`run-report.json`, `daily-check.json`, `reminders.json`, `weekly-digest.json`) using `__CHAT_ID__` and `__CREDENTIAL_ID__` placeholders injected at import time via `n8n/import.sh`.
- **Windows Watchdog (`windows/watchdog/`)**: See [windows/watchdog/README.md](windows/watchdog/README.md) for installation and Pester test instructions.

## License

**All Rights Reserved** — Copyright © 2026 Soroosh Gholami. See [LICENSE](LICENSE).
