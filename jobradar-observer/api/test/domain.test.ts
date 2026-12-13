import { describe, expect, it } from 'vitest';

import { buildCosts, costDay } from '../src/domain/costs';
import { buildPipeline, sourceStatus, type PipelineInput } from '../src/domain/pipeline';
import { runReason } from '../src/domain/reason';
import { activeStage, runEvents, stageSpans } from '../src/domain/timeline';
import type { LogEvent, RunRow, RunSummary, SourceRunRow } from '../src/domain/types';
import { parseEvents } from '../src/sources/event-log';
import { readConfig } from '../src/sources/jobradar-config';

const row = (source: string, status: string, error: string | null = null, query = 'q'): SourceRunRow => ({
  run_id: 'r1', source, query, fetched: status === 'ok' ? 25 : 0, new: status === 'ok' ? 10 : 0, status, error, duration_ms: 1000,
});

// The 2026-10-13 runs: a LinkedIn 429 after two searches, and an internet drop.
const linkedin429 = [
  row('hexjobs', 'ok'), row('indeed', 'ok'), row('pracuj', 'skipped', 'disabled', '*'),
  ...Array(2).fill(row('linkedin', 'ok')),
  ...Array(3).fill(row('linkedin', 'blocked', 'LinkedIn response status code 429')),
  ...Array(7).fill(row('linkedin', 'skipped', 'source blocked')),
];
const internetDrop = [
  row('hexjobs', 'error', 'unhandled errors in a TaskGroup (1 sub-exception)', '*'),
  row('indeed', 'skipped', 'ip_check_failed', '*'), row('linkedin', 'skipped', 'ip_check_failed', '*'),
  row('pracuj', 'skipped', 'disabled', '*'),
];

describe('run reason', () => {
  it('says what the panel says', () => {
    expect(runReason('partial', linkedin429)).toBe('LinkedIn rate limited (429), 10 of 12 searches not done');
    expect(runReason('partial', internetDrop)).toBe('Hexjobs failed; Indeed and LinkedIn not run (IP check failed)');
    expect(runReason('partial', [row('hexjobs', 'ok')])).toBe('LLM step cut short');
    expect(runReason('ok', linkedin429)).toBe('');
  });

  it('gives each source a status with a word', () => {
    expect(sourceStatus(linkedin429.filter((r) => r.source === 'linkedin'))).toEqual({ status: 'warn', text: 'rate limited' });
    expect(sourceStatus([row('indeed', 'skipped', 'ip_check_failed', '*')])).toEqual({ status: 'off', text: 'IP check' });
    expect(sourceStatus([])).toEqual({ status: 'idle', text: 'not in run' });
  });
});

const run: RunRow = { run_id: 'r1', started_at: '2026-10-13T06:39:09+00:00', finished_at: '2026-10-13T08:19:19+00:00', trigger: 'scheduler', status: 'partial' };
const log: LogEvent[] = [
  { ts: '2026-10-13T06:39:09+00:00', event: 'run_start', run_id: 'r1', trigger: 'scheduler', sources: ['pracuj', 'hexjobs', 'indeed', 'linkedin'] },
  { ts: '2026-10-13T06:39:09+00:00', event: 'source_done', run_id: 'r1', source: 'pracuj', status: 'skipped', fetched: 0, new: 0 },
  { ts: '2026-10-13T06:59:35+00:00', event: 'hexjobs_details_deferred', offers: 2810, max_details_per_run: 250 },
  { ts: '2026-10-13T06:59:36+00:00', event: 'source_done', run_id: 'r1', source: 'hexjobs', status: 'ok', fetched: 3330, new: 200, forgotten: 287 },
  { ts: '2026-10-13T07:04:23+00:00', event: 'source_done', run_id: 'r1', source: 'indeed', status: 'ok', fetched: 191, new: 101, forgotten: 0 },
  { ts: '2026-10-13T07:05:01+00:00', event: 'source_waiting', source: 'linkedin', after_query: 'x', seconds: 600 },
  { ts: '2026-10-13T07:30:04+00:00', event: 'source_done', run_id: 'r1', source: 'linkedin', status: 'partial', fetched: 110, new: 52, forgotten: 0 },
  { ts: '2026-10-13T08:19:19+00:00', event: 'llm_time_limit', minutes: 100 },
  { ts: '2026-10-13T08:19:19+00:00', event: 'run_finished', run_id: 'r1', status: 'partial', new: 353 },
  { ts: '2026-10-13T08:19:20+00:00', event: 'notify', count: 3, shown: true },
  { ts: '2026-10-13T09:28:26+00:00', event: 'run_start', run_id: 'r2', trigger: 'retry', sources: ['linkedin'] },
];

describe('timeline', () => {
  it('matches events to the run by id, or by time when they have none', () => {
    const own = runEvents(log, run, '2026-10-13T12:00:00+00:00');
    expect(own).toHaveLength(10);
    expect(own.some((event) => event.run_id === 'r2')).toBe(false);
  });

  it('measures each source and the scoring step', () => {
    const spans = stageSpans(run, runEvents(log, run, run.finished_at!), run.finished_at!);
    const minutes = Object.fromEntries(spans.map((span) => [span.stage, Math.round((span.ms ?? 0) / 60000)]));
    expect(minutes).toMatchObject({ hexjobs: 20, indeed: 5, linkedin: 26, analysis: 49 });
  });

  it('finds the stage a live run is in', () => {
    expect(activeStage(log.slice(0, 4))).toBe('indeed');
    expect(activeStage(log.slice(0, 7))).toBe('llm');
    expect(activeStage([{ ts: 'x', event: 'run_start', run_id: 'r2', sources: ['linkedin'] }])).toBe('linkedin');
  });

  it('reads JSON lines and skips the rest', () => {
    const text = '{"ts": "2026-10-13T06:39:09+00:00", "event": "run_start"}\n2026-10-13 10:45:50,014 - ERROR - JobSpy:LinkedIn - 429\n{"ts": "cut';
    expect(parseEvents(text)).toEqual([{ ts: '2026-10-13T06:39:09+00:00', event: 'run_start' }]);
  });
});

describe('costs', () => {
  const group = (day: string, calls: number, model = 'gpt-6-luna') => ({
    day, provider: model === 'gpt-6-luna' ? 'openai-luna' : 'gemini-lite', model, calls, answered: calls,
    inputTokens: calls * 2000, outputTokens: calls * 900, reasoningTokens: calls * 700,
  });

  it('prices stored tokens exactly and estimates days before them', () => {
    // 2000 in + 900 out tokens at $0.10 / $0.50 per million = $0.00065 a call.
    expect(costDay('2026-10-14', 100, [group('2026-10-14', 100)]).usd).toBeCloseTo(0.065, 6);
    expect(costDay('2026-10-14', 100, [group('2026-10-14', 100)]).exact).toBe(true);
    const mixed = costDay('2026-10-13', 300, [group('2026-10-13', 20)]);
    expect(mixed.exact).toBe(false);
    expect(mixed.usd).toBeCloseTo(20 * 0.00065 + 280 * 0.0008, 6);
    expect(costDay('2026-10-08', 150, []).usd).toBe(0); // free Gemini days
    expect(costDay('2026-10-14', 50, [group('2026-10-14', 50, 'gemini-3.1-flash-lite')]).usd).toBe(0);
  });

  it('adds up the month, the credit and the cost per job', () => {
    const costs = buildCosts({
      usage: [{ day: '2026-10-11', calls: 25 }, { day: '2026-10-12', calls: 200 }, { day: '2026-10-13', calls: 300 }],
      groups: [group('2026-10-13', 10)],
      today: '2026-10-13',
      cap: 300,
      days: 7,
    });
    expect(costs.days).toHaveLength(7);
    expect(costs.days.at(-1)).toMatchObject({ day: '2026-10-13', calls: 300, exact: false });
    expect(costs.today).toMatchObject({ calls: 300, cap: 300 });
    const used = 25 * 0.0008 + 200 * 0.0008 + 10 * 0.00065 + 290 * 0.0008;
    expect(costs.credit.usedUsd).toBeCloseTo(used, 6);
    expect(costs.credit.leftUsd).toBeCloseTo(5 - used, 6);
    expect(costs.month.usd).toBeCloseTo(used, 6);
    expect(costs.perJobUsd).toBeCloseTo(0.00065, 8);
  });
});

describe('pipeline', () => {
  const summary: RunSummary = {
    id: 'r1', trigger: 'scheduler', startedAt: run.started_at, finishedAt: run.finished_at, status: 'partial',
    reason: runReason('partial', linkedin429), durationMs: 6010000, newJobs: 353, sources: [],
  };
  const input = (overrides: Partial<PipelineInput> = {}): PipelineInput => ({
    run: summary,
    rows: linkedin429,
    events: runEvents(log, run, run.finished_at!),
    spans: stageSpans(run, runEvents(log, run, run.finished_at!), run.finished_at!),
    live: false,
    activeStage: null,
    planned: ['pracuj', 'hexjobs', 'indeed', 'linkedin'],
    analysis: { llm: 725, skipped: 1529 },
    llm: { exact: false, providers: [], dayCalls: 300, dayCap: 300, stopAfterMinutes: 100 },
    inbox: { newJobs: [], minScore: 50, notifyScore: 75, inboxNow: 244, applied: 3 },
    hexjobsDetailBudget: 250,
    linkedinTicks: null,
    retries: [],
    ...overrides,
  });

  it('marks the limited source and the LLM limit, each with a word', () => {
    const pipeline = buildPipeline(input());
    const node = (id: string) => pipeline.nodes.find((item) => item.id === id)!;
    expect(node('linkedin')).toMatchObject({ status: 'warn', statusText: 'rate limited' });
    expect(node('hexjobs')).toMatchObject({ status: 'ok' });
    expect(node('llm')).toMatchObject({ status: 'warn', statusText: 'time limit' });
    expect(node('store').detail).toMatchObject({ kind: 'store', forgotten: 287 });
    expect(node('hexjobs').detail).toMatchObject({ kind: 'source', deferred: 2810, detailBudget: 250 });
    expect(pipeline.edges.find((edge) => edge.id === 'linkedin-store')?.state).toBe('warn');
    expect(pipeline.edges.find((edge) => edge.id === 'inbox-schedule')?.label).toBe('next run');
    expect(pipeline.edges.some((edge) => edge.source === edge.target)).toBe(false); // no loop under LinkedIn (asked 2026-10-18)
  });

  it('shows a live run at its current stage, later stages waiting', () => {
    const pipeline = buildPipeline(input({ live: true, activeStage: 'indeed', rows: linkedin429.filter((r) => r.source === 'hexjobs') }));
    const status = Object.fromEntries(pipeline.nodes.map((node) => [node.id, node.status]));
    expect(status).toMatchObject({ hexjobs: 'ok', indeed: 'running', linkedin: 'waiting', llm: 'waiting', inbox: 'waiting', schedule: 'running' });
    expect(pipeline.edges.find((edge) => edge.id === 'ip-indeed')?.state).toBe('active');
  });

  it('shows the LinkedIn ticks on a daily run that left LinkedIn to them', () => {
    const rows = [row('hexjobs', 'ok'), row('indeed', 'ok'), row('linkedin', 'skipped', 'trickle', '*')];
    const ticks = {
      enabled: true, lastTick: '2026-10-17T12:00:00+00:00', nextTick: '2026-10-17T13:30:00+00:00', pausedUntil: null,
      blockedInRow: 0, reason: '', today: { ticks: 5, new: 12, blocked: 1 },
      recent: [{ id: 't1', startedAt: '2026-10-17T12:00:00+00:00', status: 'ok', blocked: false, new: 3, query: 'noc engineer' }],
    };
    const pipeline = buildPipeline(input({ rows, linkedinTicks: ticks }));
    const linkedin = pipeline.nodes.find((node) => node.id === 'linkedin')!;
    expect(linkedin).toMatchObject({ status: 'ok', statusText: 'every 90 min', metric: { value: '12', label: 'new today' } });
    expect(linkedin.lines[0]).toBe('5 ticks today, 1 blocked');
    expect(linkedin.detail).toMatchObject({ kind: 'source', ticks: [{ query: 'noc engineer' }] });
    // Wired like the other sources, with today's ticks on the lines: blue while they work.
    const edge = (built: typeof pipeline, id: string) => built.edges.find((item) => item.id === id);
    expect(edge(pipeline, 'ip-linkedin')).toMatchObject({ label: '5 ticks today', state: 'flow', volume: 5 });
    expect(edge(pipeline, 'linkedin-store')).toMatchObject({ label: '12 new today', state: 'flow', volume: 12 });
    expect(pipeline.edges.some((item) => item.source === item.target)).toBe(false);
    const paused = buildPipeline(input({ rows, linkedinTicks: { ...ticks, pausedUntil: '2026-10-17T18:00:00+00:00' } }));
    expect(paused.nodes.find((node) => node.id === 'linkedin')).toMatchObject({ status: 'warn', statusText: 'paused' });
    // Inbound line from healthy IP stays blue; outbound line from paused LinkedIn turns pink.
    expect(edge(paused, 'ip-linkedin')).toMatchObject({ label: 'ticks paused', state: 'flow' });
    expect(edge(paused, 'linkedin-store')).toMatchObject({ state: 'warn' });
  });

  it('leaves sources a retry did not plan out of the live run', () => {
    const pipeline = buildPipeline(input({ live: true, activeStage: 'linkedin', planned: ['linkedin'], rows: [] }));
    const status = Object.fromEntries(pipeline.nodes.map((node) => [node.id, node.status]));
    expect(status).toMatchObject({ hexjobs: 'idle', indeed: 'idle', linkedin: 'running', rules: 'waiting' });
  });

  it('marks llm-inbox warn (not rules-llm) when LLM hits its daily cap', () => {
    const capped = buildPipeline(input({
      events: [],
      llm: {
        exact: true,
        providers: [{ provider: 'x', model: 'm', calls: 10, answered: 10, inputTokens: 10, outputTokens: 10, reasoningTokens: 0, usd: 0.01, paid: true }],
        dayCalls: 300,
        dayCap: 300,
        stopAfterMinutes: 100,
      },
      inbox: { newJobs: [{ id: 'j1', title: 'SRE', company: 'Co', source: 'hexjobs', score: 80, stage: 'new', url: 'https://example.com' }], minScore: 50, notifyScore: 75, inboxNow: 1, applied: 0 },
    }));
    expect(capped.nodes.find((node) => node.id === 'llm')).toMatchObject({ status: 'warn', statusText: 'daily cap' });
    expect(capped.edges.find((edge) => edge.id === 'rules-llm')?.state).toBe('flow');
    expect(capped.edges.find((edge) => edge.id === 'llm-inbox')?.state).toBe('warn');
  });
});

describe('config', () => {
  it('reads the settings it shows, with JobRadar defaults', () => {
    const config = readConfig('run:\n  timezone: Europe/Warsaw\n  llm_stop_after_minutes: 100\nllm:\n  max_calls_per_day: 300\n  providers:\n    - {name: openai-luna, model: gpt-6-luna}\npanel:\n  default_min_score: 50\n');
    expect(config).toMatchObject({ llmCallsPerDay: 300, minScore: 50, notifyScore: 75, providers: [{ name: 'openai-luna', model: 'gpt-6-luna' }] });
    expect(readConfig('')).toMatchObject({ llmCallsPerDay: 300, timezone: 'Europe/Warsaw', panelUrl: 'http://127.0.0.1:8765' });
    expect(readConfig('panel:\n  host: localhost\n  port: 8766\n').panelUrl).toBe('http://localhost:8766');
    expect(readConfig('panel:\n  host: "::1"\n').panelUrl).toBe('http://[::1]:8765');
  });
});

describe('credit from the OpenAI billing figure', () => {
  const luna = (day: string, calls: number) => ({
    day, provider: 'openai-luna', model: 'gpt-6-luna', calls, answered: calls,
    inputTokens: calls * 2000, outputTokens: calls * 900, reasoningTokens: calls * 700,
  });

  it('starts from what OpenAI said and adds the calls after it', () => {
    // 13 Oct: OpenAI showed $0.59 used, $4.41 left (it also counts the model tests of 11 Oct).
    const costs = buildCosts({
      usage: [{ day: '2026-10-11', calls: 25 }, { day: '2026-10-12', calls: 200 }, { day: '2026-10-13', calls: 300 }, { day: '2026-10-14', calls: 100 }],
      groups: [luna('2026-10-14', 100)],
      today: '2026-10-14',
      cap: 300,
      days: 7,
      checkpoint: { creditUsd: 5, usedUsd: 0.59, checkedAt: '2026-10-13T13:34:00+00:00', day: '2026-10-13', sameDayAfterUsd: 0.002 },
    });
    expect(costs.credit.reportedUsd).toBe(0.59);
    expect(costs.credit.usedUsd).toBeCloseTo(0.59 + 0.002 + 0.065, 6);
    expect(costs.credit.leftUsd).toBeCloseTo(5 - 0.657, 6);
    expect(costs.credit.sinceCheckUsd).toBeCloseTo(0.067, 6);
    expect(costs.month.usd).toBeCloseTo(0.657, 6);
    expect(costs.month.estimatedPart).toBe(0);
  });

  it('reads the checkpoint, or nothing when it is missing or wrong', async () => {
    const { readObserverConfig } = await import('../src/sources/observer-config');
    expect(readObserverConfig('openai_credit:\n  credit_usd: 5\n  used_usd: 0.59\n  checked_at: "2026-10-13T17:04:00+03:30"\n').credit).toEqual({
      creditUsd: 5, usedUsd: 0.59, checkedAt: '2026-10-13T13:34:00+00:00',
    });
    expect(readObserverConfig('').credit).toBeNull();
    expect(readObserverConfig('openai_credit:\n  used_usd: 0.59\n  checked_at: soon\n').credit).toBeNull();
  });
});
