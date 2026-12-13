# Security & Privacy Policy

JobRadar System is designed as a **local-first, single-user** platform with strict data boundaries.

## Core Security Controls

1. **Localhost-Only Services**:
   - JobRadar Panel binds exclusively to `127.0.0.1:8765`.
   - JobRadar Observer binds exclusively to `127.0.0.1:8770`.
   - Neither service exposes network interfaces to LAN or public internet by default.
2. **Strict Read-Only Observability**:
   - `jobradar-observer` opens SQLite WAL databases with `SQLITE_OPEN_READONLY` and never mutates job or application records.
3. **Secret Isolation**:
   - API keys (`OPENAI_API_KEY`, `GEMINI_API_KEY`) and optional credentials (`IMAP_USER`, `IMAP_APP_PASSWORD`, Telegram bot tokens) are loaded solely from user-owned files outside the repository (`~/.config/jobradar/.env` and `~/.config/jobradar-observer/` with `chmod 600`).
   - Application logs never print secret values.
   - `.gitignore` explicitly excludes `.env`, `config/profile.yaml`, `config/config.yaml`, SQLite databases, logs, and local backups.
4. **Desktop WebView Sandboxing**:
   - `jobradar_desktop` opens external job links in the system default browser and blocks non-HTTP schemes (`file:`, custom app URIs) from navigating inside the WebView2 window.
5. **Safe Automation Defaults**:
   - Windows Task Scheduler scripts run at standard user privilege (no Administrator elevation required) and support `-WhatIf` dry-run previews.

## Reporting a Vulnerability

If you discover a security issue in this repository, please open a GitHub Security Advisory or contact the repository owner privately rather than posting exploit details in a public issue.
