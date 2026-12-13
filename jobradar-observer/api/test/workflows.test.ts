import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// The n8n workflows (n8n/workflows/*.json) run their Code nodes here, with n8n's helpers stood in:
// the workflow's static data, $input and $('<node>'). Telegram either takes the messages or fails.
// A failed send stops the execution, and n8n keeps what the earlier nodes wrote to the static data
// even then: on 2026-10-24 the weekly digest marked its week done, Telegram was out of reach (VPN),
// and that week's digest was lost. So each workflow marks what it sent only after the send.

type Json = Record<string, any>;
type Item = { json: Json };
interface Workflow {
  nodes: { name: string; parameters: { jsCode?: string } }[];
  connections: Record<string, { main: { node: string }[][] }>;
}

function load(name: string): Workflow {
  return JSON.parse(readFileSync(join(__dirname, '..', '..', 'n8n', 'workflows', `${name}.json`), 'utf8')) as Workflow;
}

/** One execution of a workflow: Code nodes run in order and see the earlier nodes' output. */
class Execution {
  private readonly outputs: Record<string, Item[]> = {};

  constructor(
    private readonly workflow: Workflow,
    private readonly state: Json,
  ) {}

  /** The output of a node that is not code here (an HTTP request). */
  given(node: string, json: Json): void {
    this.outputs[node] = [{ json }];
  }

  code(node: string, input: Item[] = [{ json: {} }]): Item[] {
    const found = this.workflow.nodes.find((item) => item.name === node);
    if (!found?.parameters.jsCode) throw new Error(`no Code node "${node}"`);
    const body = new Function('$getWorkflowStaticData', '$input', '$', found.parameters.jsCode);
    const output = (body(
      () => this.state,
      { first: () => input[0], all: () => input },
      (name: string) => ({ first: () => this.outputs[name][0], all: () => this.outputs[name] }),
    ) ?? []) as Item[];
    this.outputs[node] = output;
    return output;
  }

  /** Telegram took the messages (or failed): the nodes after "Send to Telegram" run only if it took them. */
  send(messages: Item[], result: 'ok' | 'fail'): 'sent' | 'failed' {
    if (result === 'fail') return 'failed';
    for (const next of this.workflow.connections['Send to Telegram']?.main.flat() ?? []) {
      this.code(next.node, messages.map(() => ({ json: { ok: true } })));
    }
    return 'sent';
  }
}

/** Tehran wall-clock time, as the workflows read it. */
function at(tehran: string): void {
  vi.setSystemTime(new Date(`${tehran}+03:30`));
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] });
});

afterEach(() => {
  vi.useRealTimers();
});

describe('every workflow that sends to Telegram', () => {
  it.each(['daily-check', 'reminders', 'run-report', 'weekly-digest'])('%s marks what it sent after the send', (name) => {
    expect(load(name).connections['Send to Telegram']?.main.flat().map((next) => next.node)).toEqual(['Mark as sent']);
  });
});

describe('weekly digest', () => {
  const workflow = load('weekly-digest');
  const digest = {
    counts: { new75: 2, new60: 5, inbox75: 3, inbox60: 9, appliedThisWeek: 1, appliedTotal: 4 },
    minScore: 75,
    best: [],
    closingSoon: [],
    followUps: [],
    runs: { ok: 6, partial: 0, failed: 0, skipped: 0 },
    linkedin: { ticks: 10, new: 12, blocked: 1 },
    costs: { weekUsd: 0.9, creditLeftUsd: 3.1, daysLeft: 24 },
  };
  const tick = (state: Json, result: 'ok' | 'fail') => {
    const execution = new Execution(workflow, state);
    if (!execution.code('Due this week?').length) return 'not due';
    const messages = execution.code('Write the digest', [{ json: digest }]);
    return messages.length ? execution.send(messages, result) : 'nothing';
  };

  it('keeps the week open when Telegram fails, tries again 30 minutes later, then marks it', () => {
    const state: Json = { lastWeek: '2026-10-17' };
    at('2026-10-24T09:50:00');
    expect(tick(state, 'ok')).toBe('not due'); // the week opens on Saturday 10:00
    at('2026-10-24T11:19:00');
    expect(tick(state, 'fail')).toBe('failed');
    expect(state.lastWeek).toBe('2026-10-17');
    at('2026-10-24T11:29:00');
    expect(tick(state, 'ok')).toBe('not due');
    at('2026-10-24T11:50:00');
    expect(tick(state, 'ok')).toBe('sent');
    expect(state).toEqual({ lastWeek: '2026-10-24', lastTry: null });
    at('2026-10-24T12:00:00');
    expect(tick(state, 'ok')).toBe('not due');
  });

  it('tries again at the next tick when the observer did not answer', () => {
    const state: Json = { lastWeek: '2026-10-17' };
    at('2026-10-24T10:05:00');
    const execution = new Execution(workflow, state);
    expect(execution.code('Due this week?')).toHaveLength(1);
    expect(execution.code('Write the digest', [{ json: { error: 'connect ECONNREFUSED' } }])).toEqual([]);
    at('2026-10-24T10:15:00');
    expect(tick(state, 'ok')).toBe('sent');
  });
});

describe('daily check', () => {
  const workflow = load('daily-check');
  const costs = { credit: { leftUsd: 3.1, daysLeft: 24, perDayUsd: 0.13 } };
  const quiet = () => {
    const now = new Date().toISOString();
    return { now, daily: { writtenAt: now, state: 'done' }, lastRun: { startedAt: now, status: 'ok' }, linkedin: { blockedInRow: 0 } };
  };
  const tick = (state: Json, overview: Json, result: 'ok' | 'fail') => {
    const execution = new Execution(workflow, state);
    if (!execution.code('Due today?').length) return 'not due';
    execution.given('Overview', overview);
    const messages = execution.code('Anything wrong?', [{ json: costs }]);
    return messages.length ? execution.send(messages, result) : 'nothing';
  };

  it('keeps the day open when Telegram fails and tries again 30 minutes later', () => {
    const state: Json = {};
    const down = { error: 'connect ECONNREFUSED 127.0.0.1:8770' };
    at('2026-10-24T13:05:00');
    expect(tick(state, down, 'fail')).toBe('failed');
    expect(state.lastDay).toBeUndefined();
    at('2026-10-24T13:15:00');
    expect(tick(state, down, 'ok')).toBe('not due');
    at('2026-10-24T13:40:00');
    expect(tick(state, down, 'ok')).toBe('sent');
    expect(state.lastDay).toBe('2026-10-24');
    expect(state.lastTry).toBeNull();
  });

  it('marks a quiet day done without a message', () => {
    const state: Json = {};
    at('2026-10-24T13:05:00');
    expect(tick(state, quiet(), 'ok')).toBe('nothing');
    expect(state.lastDay).toBe('2026-10-24');
    at('2026-10-24T13:15:00');
    expect(tick(state, quiet(), 'ok')).toBe('not due');
  });
});

describe('reminders', () => {
  const workflow = load('reminders');
  const reminders = {
    followUps: [{ id: 'job-1', stage: 1, days: 7, title: 'Network Engineer', url: 'https://example.com/1', company: 'Acme' }],
    closingSoon: [],
  };
  const tick = (state: Json, result: 'ok' | 'fail') => {
    const execution = new Execution(workflow, state);
    if (!execution.code('Due today?').length) return 'not due';
    const messages = execution.code('Anything new to do?', [{ json: reminders }]);
    return messages.length ? execution.send(messages, result) : 'nothing';
  };

  it('remembers a reminder as sent only once Telegram took it', () => {
    const state: Json = {};
    at('2026-10-24T12:05:00');
    expect(tick(state, 'fail')).toBe('failed');
    expect(state.sent?.['f:job-1:1']).toBeUndefined();
    expect(state.lastDay).toBeUndefined();
    at('2026-10-24T12:15:00');
    expect(tick(state, 'ok')).toBe('not due');
    at('2026-10-24T12:40:00');
    expect(tick(state, 'ok')).toBe('sent');
    expect(state.sent['f:job-1:1']).toBeDefined();
    expect(state.lastDay).toBe('2026-10-24');
    at('2026-10-25T12:05:00');
    expect(tick(state, 'ok')).toBe('nothing'); // already sent; the day is done without a message
    expect(state.lastDay).toBe('2026-10-25');
  });
});

describe('run report', () => {
  const workflow = load('run-report');
  const run = (id: string, trigger: string) => ({
    id,
    trigger,
    status: 'ok',
    reason: null,
    newJobs: 3,
    startedAt: '2026-10-24T06:00:00Z',
    finishedAt: '2026-10-24T06:40:00Z',
  });
  const pipeline = (details: Json) => ({
    run: details,
    nodes: [
      { id: 'inbox', detail: { top: [], notifyScore: 75, minScore: 50, newAtMin: 1, newAtNotify: 0 } },
      { id: 'llm', detail: { exact: true, calls: 2, usd: 0.002 } },
      { id: 'hexjobs', title: 'Hexjobs', metric: { value: 3 }, detail: { queries: ['linux'] } },
      { id: 'indeed', title: 'Indeed', metric: { value: 0 }, detail: { queries: [] } },
      { id: 'linkedin', title: 'LinkedIn', metric: { value: 0 }, detail: { queries: [] } },
    ],
  });
  const runs = [run('daily-1', 'scheduler'), run('tick-1', 'trickle')];
  const tick = (state: Json, result: 'ok' | 'fail') => {
    const execution = new Execution(workflow, state);
    const fresh = execution.code(
      'Runs not reported yet',
      runs.map((json) => ({ json })),
    );
    if (!fresh.length) return 'not due';
    const messages = execution.code(
      'Write the message',
      fresh.map((item) => ({ json: pipeline(item.json) })),
    );
    return messages.length ? execution.send(messages, result) : 'nothing';
  };

  it('reports a run only once Telegram took its message; a quiet tick needs none', () => {
    const state: Json = { started: true, reported: ['older'] };
    at('2026-10-24T10:15:00');
    expect(tick(state, 'fail')).toBe('failed');
    expect(state.reported).toEqual(['older', 'tick-1']);
    at('2026-10-24T10:25:00');
    expect(tick(state, 'ok')).toBe('not due');
    at('2026-10-24T10:50:00');
    expect(tick(state, 'ok')).toBe('sent');
    expect(state.reported).toEqual(['older', 'tick-1', 'daily-1']);
    expect(state.lastTry).toBeNull();
    at('2026-10-24T10:55:00');
    expect(tick(state, 'ok')).toBe('not due');
  });
});
