import { mkdtempSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';

import { afterAll, beforeAll, describe, expect, it } from 'vitest';

import { ObserverService, nextDaily } from '../src/observer.service';
import type { Settings } from '../src/settings';

// The tables the observer reads, as JobRadar 1.12.0 creates them (src/jobradar/db.py).
const JOBS_SCHEMA = `
CREATE TABLE jobs (id TEXT PRIMARY KEY, source TEXT NOT NULL, source_id TEXT NOT NULL, url TEXT NOT NULL,
  title TEXT NOT NULL, company TEXT, first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, dedupe_key TEXT NOT NULL, canonical_id TEXT);
CREATE TABLE analysis (job_id TEXT PRIMARY KEY, rules_json TEXT NOT NULL, llm_json TEXT, stage TEXT, role_family TEXT,
  score INTEGER NOT NULL, breakdown_json TEXT NOT NULL, status TEXT NOT NULL, analysed_at TEXT NOT NULL);
CREATE TABLE runs (run_id TEXT PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT, trigger TEXT NOT NULL, status TEXT NOT NULL);
CREATE TABLE source_runs (run_id TEXT NOT NULL, source TEXT NOT NULL, query TEXT NOT NULL, fetched INTEGER NOT NULL DEFAULT 0,
  new INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL, duration_ms INTEGER, error TEXT);
CREATE TABLE llm_usage (day TEXT PRIMARY KEY, calls INTEGER NOT NULL DEFAULT 0);
CREATE TABLE llm_calls (ts TEXT NOT NULL, day TEXT NOT NULL, job_id TEXT, provider TEXT NOT NULL, model TEXT NOT NULL,
  answered INTEGER NOT NULL, input_tokens INTEGER, output_tokens INTEGER, reasoning_tokens INTEGER);
`;

let dir: string;
let service: ObserverService;
const NOW = new Date('2026-10-14T07:00:00Z');

beforeAll(() => {
  dir = mkdtempSync(join(tmpdir(), 'observer-test-'));
  const db = new DatabaseSync(join(dir, 'jobradar.db'));
  db.exec('PRAGMA journal_mode = WAL;' + JOBS_SCHEMA);
  db.exec(`
    INSERT INTO runs VALUES ('old', '2026-10-13T06:39:09+00:00', '2026-10-13T08:19:19+00:00', 'scheduler', 'partial');
    INSERT INTO runs VALUES ('new', '2026-10-14T06:00:00+00:00', '2026-10-14T06:50:00+00:00', 'scheduler', 'ok');
    INSERT INTO source_runs VALUES ('old', 'linkedin', 'noc engineer', 25, 10, 'ok', 1000, NULL);
    INSERT INTO source_runs VALUES ('old', 'linkedin', 'soc analyst', 0, 0, 'blocked', 1000, 'LinkedIn response status code 429');
    INSERT INTO source_runs VALUES ('new', 'hexjobs', 'linux administrator', 150, 2, 'ok', 60000, NULL);
    INSERT INTO source_runs VALUES ('new', 'indeed', 'linux administrator', 10, 1, 'ok', 3000, NULL);
    INSERT INTO jobs VALUES ('j1', 'hexjobs', 's1', 'https://example.test/1', 'Linux Administrator', 'Acme', '2026-10-14T06:10:00+00:00', '2026-10-14T06:10:00+00:00', 'acme|linux', NULL);
    INSERT INTO jobs VALUES ('j2', 'hexjobs', 's2', 'https://example.test/2', 'NOC Engineer', 'Beta', '2026-10-14T06:12:00+00:00', '2026-10-14T06:12:00+00:00', 'beta|noc', NULL);
    INSERT INTO jobs VALUES ('j3', 'indeed', 's3', 'https://example.test/3', 'NOC Engineer', 'Beta', '2026-10-14T06:20:00+00:00', '2026-10-14T06:20:00+00:00', 'beta|noc', 'j2');
    INSERT INTO jobs VALUES ('j4', 'indeed', 's4', 'https://example.test/4', 'Help Desk', 'Gamma', '2026-10-12T06:20:00+00:00', '2026-10-14T06:20:00+00:00', 'gamma|help', NULL);
    INSERT INTO analysis VALUES ('j1', '{}', '{}', 'A', 'linux_admin', 82, '{}', 'llm', '2026-10-14T06:40:00+00:00');
    INSERT INTO analysis VALUES ('j2', '{}', '{}', 'A', 'noc', 61, '{}', 'llm', '2026-10-14T06:41:00+00:00');
    INSERT INTO analysis VALUES ('j3', '{}', NULL, 'A', 'noc', 61, '{}', 'skipped', '2026-10-14T06:41:00+00:00');
    INSERT INTO analysis VALUES ('j4', '{}', '{}', 'C', 'it_support', 55, '{}', 'llm', '2026-10-14T06:42:00+00:00');
    INSERT INTO llm_usage VALUES ('2026-10-13', 300);
    INSERT INTO llm_usage VALUES ('2026-10-14', 2);
    INSERT INTO llm_calls VALUES ('2026-10-14T06:40:00+00:00', '2026-10-14', 'j1', 'openai-luna', 'gpt-6-luna', 1, 2000, 900, 700);
    INSERT INTO llm_calls VALUES ('2026-10-14T06:41:00+00:00', '2026-10-14', 'j2', 'openai-luna', 'gpt-6-luna', 1, 2000, 900, 700);
  `);
  db.close();
  const tracker = new DatabaseSync(join(dir, 'tracker.db'));
  tracker.exec(`CREATE TABLE applications (job_id TEXT PRIMARY KEY, status TEXT NOT NULL, updated_at TEXT NOT NULL);
    INSERT INTO applications VALUES ('j4', 'applied', '2026-10-13');`);
  tracker.close();
  writeFileSync(
    join(dir, 'scheduler.log'),
    [
      '{"ts": "2026-10-14T06:00:00+00:00", "event": "run_start", "run_id": "new", "trigger": "scheduler", "sources": ["hexjobs", "indeed"]}',
      '{"ts": "2026-10-14T06:20:00+00:00", "event": "source_done", "run_id": "new", "source": "hexjobs", "status": "ok", "fetched": 150, "new": 2, "forgotten": 4}',
      '{"ts": "2026-10-14T06:25:00+00:00", "event": "source_done", "run_id": "new", "source": "indeed", "status": "ok", "fetched": 10, "new": 1, "forgotten": 0}',
      '{"ts": "2026-10-14T06:50:00+00:00", "event": "run_finished", "run_id": "new", "status": "ok", "new": 3}',
      '{"ts": "2026-10-14T06:50:01+00:00", "event": "notify", "count": 1, "shown": true}',
      '',
    ].join('\n'),
  );
  writeFileSync(join(dir, 'observer.yaml'), 'openai_credit:\n  credit_usd: 5\n  used_usd: 0.5\n  checked_at: "2026-10-14T06:40:30Z"\n');
  writeFileSync(join(dir, 'config.yaml'),'run:\n  timezone: Europe/Warsaw\nllm:\n  max_calls_per_day: 300\npanel:\n  default_min_score: 50\n');
  const settings: Settings = {
    host: '127.0.0.1', port: 0, dataDir: dir, configPath: join(dir, 'config.yaml'),
    observerConfigPath: join(dir, 'observer.yaml'), webDist: dir, dailyAt: '09:30',
    qdrantUrl: 'http://127.0.0.1:1', modelDir: dir, observerDataDir: dir,
  };
  service = new ObserverService(settings, () => NOW);
});

afterAll(() => {
  service.onModuleDestroy();
  rmSync(dir, { recursive: true, force: true });
});

describe('observer service on a JobRadar database', () => {
  it('lists runs newest first with their reason', () => {
    const runs = service.runs(10);
    expect(runs.map((run) => run.id)).toEqual(['new', 'old']);
    expect(runs[1]).toMatchObject({ status: 'partial', reason: 'LinkedIn rate limited (429), 1 of 2 searches not done', newJobs: 10 });
    expect(runs[0].durationMs).toBe(50 * 60 * 1000);
  });

  it('builds the latest run as a pipeline with exact costs', () => {
    const pipeline = service.pipeline('latest');
    expect(pipeline.run.id).toBe('new');
    const node = (id: string) => pipeline.nodes.find((item) => item.id === id)!;
    expect(node('hexjobs')).toMatchObject({ status: 'ok', metric: { value: '2' } });
    expect(node('linkedin')).toMatchObject({ status: 'idle', statusText: 'not in run' });
    expect(node('rules').detail).toMatchObject({ kind: 'rules', analysed: 4, byStatus: { llm: 3, skipped: 1 } });
    expect(node('llm').detail).toMatchObject({ kind: 'llm', exact: true, calls: 2, dayCalls: 2 });
    expect((node('llm').detail as { usd: number }).usd).toBeCloseTo(0.0013, 8);
    // Canonical new roles only: j3 is a copy of j2; j4 was found before the run.
    expect(node('inbox').detail).toMatchObject({ kind: 'inbox', newInRun: 2, newAtMin: 2, newAtNotify: 1, toasts: 1, inboxNow: 2, applied: 1 });
    expect(node('store').detail).toMatchObject({ kind: 'store', forgotten: 4 });
  });

  it('keeps scoring counts for the newest run only and estimates old costs', () => {
    const old = service.pipeline('old');
    const node = (id: string) => old.nodes.find((item) => item.id === id)!;
    expect(node('rules').detail).toMatchObject({ analysed: 0, known: false });
    expect(node('rules').statusText).toBe('not kept');
    expect(node('llm').detail).toMatchObject({ exact: false, calls: 300 });
    expect(() => service.pipeline('missing')).toThrow('No run missing');
  });

  it('adds up costs and the overview', () => {
    const costs = service.costs(7);
    expect(costs.today).toMatchObject({ day: '2026-10-14', calls: 2, cap: 300 });
    expect(costs.days.find((day) => day.day === '2026-10-13')).toMatchObject({ exact: false, calls: 300 });
    // OpenAI's figure at 06:40:30, plus the one call after it that day (2000 in, 900 out tokens).
    expect(costs.credit).toMatchObject({ reportedUsd: 0.5, checkedAt: '2026-10-14T06:40:30+00:00' });
    expect(costs.credit.usedUsd).toBeCloseTo(0.50065, 8);
    expect(costs.credit.leftUsd).toBeCloseTo(4.49935, 8);
    const overview = service.overview();
    expect(overview.active).toBeNull();
    expect(overview.inbox).toMatchObject({ atMin: 2, atNotify: 1, applied: 1 });
    expect(overview.lastRun?.id).toBe('new');
  });

  it('never writes to JobRadar files', () => {
    const before = statSync(join(dir, 'jobradar.db')).mtimeMs;
    service.runs();
    service.pipeline('latest');
    service.costs();
    expect(statSync(join(dir, 'jobradar.db')).mtimeMs).toBe(before);
  });

  it('finds the next daily run in local time', () => {
    const at = new Date(2026, 9, 14, 8, 0);
    expect(nextDaily(at, '09:30')).toEqual(new Date(2026, 9, 14, 9, 30));
    expect(nextDaily(new Date(2026, 9, 14, 10, 0), '09:30')).toEqual(new Date(2026, 9, 15, 9, 30));
    // Thursday 15 Oct after the run: Friday is off, so Saturday.
    expect(nextDaily(new Date(2026, 9, 15, 10, 0), '09:30', ['friday'])).toEqual(new Date(2026, 9, 17, 9, 30));
  });

  it("takes the daily run's start from the panel's schedule_state.json (JobRadar 1.16.0)", () => {
    expect(service.dailySchedule()).toBeNull(); // an older JobRadar: the fixed time instead
    const file = join(dir, 'schedule_state.json');
    writeFileSync(file, JSON.stringify({
      came_up: '2026-10-14T05:40:00+00:00', ready_at: '2026-10-14T05:55:00+00:00', startup_delay_minutes: 15,
      daily: { state: 'waiting', started_at: null, next_start: '2026-10-14T05:55:00+00:00' },
    }));
    try {
      expect(service.dailySchedule()).toMatchObject({
        cameUp: '2026-10-14T05:40:00+00:00', readyAt: '2026-10-14T05:55:00+00:00', state: 'waiting',
        startedAt: null, nextStart: '2026-10-14T05:55:00+00:00', startupDelayMinutes: 15,
      });
      expect(Date.now() - Date.parse(service.dailySchedule()!.writtenAt)).toBeLessThan(60_000); // the file's own time
      expect(service.overview().nextRunAt).toBe('2026-10-14T05:55:00+00:00');
    } finally {
      rmSync(file);
    }
  });

  it("names a tick by its search, not JobRadar 1.15.0's job page retry row", () => {
    const db = new DatabaseSync(join(dir, 'jobradar.db'));
    db.exec(`
      INSERT INTO runs VALUES ('tick', '2026-10-13T20:00:00+00:00', '2026-10-13T20:03:00+00:00', 'trickle', 'ok');
      INSERT INTO source_runs VALUES ('tick', 'linkedin', 'noc engineer', 25, 4, 'ok', 90000, NULL);
      INSERT INTO source_runs VALUES ('tick', 'linkedin', '(job page retry)', 1, 0, 'ok', 12000, NULL);
    `);
    try {
      expect(service.linkedinTicks().recent[0]).toMatchObject({ id: 'tick', query: 'noc engineer', new: 4, blocked: false });
      expect(service.ticksSince('2026-10-13T00:00:00Z')[0]?.query).toBe('noc engineer');
    } finally {
      db.exec("DELETE FROM source_runs WHERE run_id = 'tick'; DELETE FROM runs WHERE run_id = 'tick';");
      db.close();
    }
  });

  it('excludes dismissed (hidden) jobs from inbox counts without inflating applied', () => {
    const tracker = new DatabaseSync(join(dir, 'tracker.db'));
    tracker.exec("INSERT INTO applications VALUES ('j2', 'hidden', '2026-10-14')");
    try {
      expect(service.overview().inbox).toMatchObject({ atMin: 1, atNotify: 1, applied: 1 });
      const inbox = service.pipeline('latest').nodes.find((item) => item.id === 'inbox')!;
      expect(inbox.detail).toMatchObject({ kind: 'inbox', newInRun: 1, inboxNow: 1, applied: 1 });
    } finally {
      tracker.exec("DELETE FROM applications WHERE job_id = 'j2'");
      tracker.close();
    }
  });
});
