import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';

import { AIMessage, type BaseMessage } from '@langchain/core/messages';
import type { StructuredToolInterface } from '@langchain/core/tools';
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';

import { assertLocalPage } from '../src/api.controller';
import { runAgent, type ToolCallingModel } from '../src/ask/agent';
import { AskService, failureText, type AskParts } from '../src/ask/ask.service';
import { parseTrace, readEnvValue, redact } from '../src/ask/guard';
import { JobradarData, cityMatches } from '../src/ask/jobradar-data';
import { QuestionStore } from '../src/ask/question-store';
import { RefBook, buildTools, type ToolDeps } from '../src/ask/tools';
import { ApplyService } from '../src/apply/apply.service';
import { buildDigest, buildReminders, daysUntil, followUps, type Application } from '../src/apply/digest';
import { buildCosts } from '../src/domain/costs';
import type { ApplyKitContent, AskRecord, Costs, LinkedInTicks, RunSummary } from '../src/domain/types';
import { ObserverService } from '../src/observer.service';
import type { SearchService } from '../src/search/search.service';
import { ReadonlyDb } from '../src/sources/readonly-db';
import type { Settings } from '../src/settings';

const NOW = new Date('2026-10-17T12:00:00Z');

/** A model that replays scripted replies and remembers what it was sent. */
class ScriptedModel implements ToolCallingModel {
  sent: { messages: BaseMessage[]; toolChoice: string | undefined }[] = [];
  constructor(private readonly replies: AIMessage[]) {}
  bindTools(_tools: StructuredToolInterface[], kwargs?: { tool_choice?: 'auto' | 'none' }) {
    return {
      invoke: async (messages: BaseMessage[]) => {
        this.sent.push({ messages: [...messages], toolChoice: kwargs?.tool_choice });
        const reply = this.replies.shift();
        if (!reply) throw new Error('no more scripted replies');
        return reply;
      },
    };
  }
}

const KIT_CONTENT: ApplyKitContent = {
  cv_version: 'CV-1',
  cv_reason: 'Linux administration role.',
  fit_summary: 'He runs Linux servers.',
  cv_tweaks: ['Lead with Linux administration'],
  gaps: [{ gap: 'Ansible', how_to_address: 'Mention scripting and willingness to learn it.' }],
  cover_letter: 'Dear Acme team,\n\nI run Linux servers.',
  work_permit_note: 'I will need an employer-sponsored work permit.',
  questions_to_ask: ['How is on-call organised?'],
};

const usage = { input_tokens: 10_000, output_tokens: 2_000, total_tokens: 12_000 };
const callTool = (name: string, args: Record<string, unknown>, id = `call_${name}`) =>
  new AIMessage({ content: '', tool_calls: [{ name, args, id, type: 'tool_call' }], usage_metadata: usage });
const say = (text: string) => new AIMessage({ content: text, usage_metadata: usage });

let dir: string;
let settings: Settings;

beforeAll(() => {
  dir = mkdtempSync(join(tmpdir(), 'observer-ask-'));
  const db = new DatabaseSync(join(dir, 'jobradar.db'));
  db.exec(`PRAGMA journal_mode = WAL;
    CREATE TABLE jobs (id TEXT PRIMARY KEY, source TEXT NOT NULL, source_id TEXT NOT NULL, url TEXT NOT NULL, title TEXT NOT NULL,
      company TEXT, city TEXT, first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, salary_min REAL, salary_max REAL,
      salary_currency TEXT, salary_period TEXT, description TEXT, description_sha TEXT, dedupe_key TEXT NOT NULL, canonical_id TEXT, raw_json TEXT);
    CREATE TABLE analysis (job_id TEXT PRIMARY KEY, rules_json TEXT NOT NULL, llm_json TEXT, stage TEXT, role_family TEXT,
      score INTEGER NOT NULL, breakdown_json TEXT NOT NULL, status TEXT NOT NULL, analysed_at TEXT NOT NULL);
    CREATE TABLE runs (run_id TEXT PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT, trigger TEXT NOT NULL, status TEXT NOT NULL);
    CREATE TABLE source_runs (run_id TEXT NOT NULL, source TEXT NOT NULL, query TEXT NOT NULL, fetched INTEGER NOT NULL DEFAULT 0,
      new INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL, duration_ms INTEGER, error TEXT);
    CREATE TABLE llm_usage (day TEXT PRIMARY KEY, calls INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE llm_calls (ts TEXT NOT NULL, day TEXT NOT NULL, job_id TEXT, provider TEXT NOT NULL, model TEXT NOT NULL,
      answered INTEGER NOT NULL, input_tokens INTEGER, output_tokens INTEGER, reasoning_tokens INTEGER);
  `);
  const job = db.prepare('INSERT INTO jobs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)');
  job.run('w1', 'hexjobs', 's1', 'https://example.test/w1', 'Linux Administrator', 'Acme', 'Warszawa', '2026-10-16T08:00:00+00:00', '2026-10-17T08:00:00+00:00', 9000, 12000, 'PLN', 'month', 'Linux, Ansible, monitoring. Wspieramy wizy.', 'k1', null, '{"expires_at": "2026-10-18T21:59:59Z"}');
  job.run('w2', 'linkedin', 's2', 'https://example.test/w2', 'NOC Engineer', 'Beta', 'Warszawa', '2026-10-10T08:00:00+00:00', '2026-10-17T08:00:00+00:00', null, null, null, null, 'Network monitoring on shifts.', 'k2', null, null);
  job.run('k1', 'indeed', 's3', 'https://example.test/k1', 'SOC Analyst', 'Gamma', 'Kraków', '2026-10-17T07:00:00+00:00', '2026-10-17T08:00:00+00:00', null, null, null, null, 'SIEM, incident response.', 'k3', null, 'not json {');
  job.run('k2', 'indeed', 's4', 'https://example.test/k2', 'SOC Analyst', 'Gamma', 'Kraków', '2026-10-17T07:10:00+00:00', '2026-10-17T08:00:00+00:00', null, null, null, null, 'SIEM, incident response.', 'k3', 'k1', null);
  job.run('h1', 'hexjobs', 's5', 'https://example.test/h1', 'Help Desk', 'Delta', 'Łódź', '2026-10-15T07:00:00+00:00', '2026-10-17T08:00:00+00:00', null, null, null, null, 'Support desk.', 'k4', null, '{"expires_at": "2026-10-18T21:59:59Z"}');
  const analysis = db.prepare("INSERT INTO analysis VALUES (?, ?, ?, ?, ?, ?, ?, 'llm', '2026-10-17T08:00:00+00:00')");
  const llm = (extra: Record<string, unknown>) => JSON.stringify({ matched_skills: ['linux'], missing_skills: ['ansible'], polish: 'not_required', work_mode: 'hybrid', ...extra });
  analysis.run('w1', '{}', llm({ foreigners_signal: true, summary: 'Runs Linux servers.', missing_skills: ['ansible', 'terraform'] }), 'A', 'linux_admin', 82, JSON.stringify({ parts: [{ label: '+10 stage A' }] }));
  analysis.run('w2', '{}', llm({ polish: 'required' }), 'A', 'noc', 64, '{}');
  analysis.run('k1', '{}', llm({ work_mode: 'onsite' }), 'B', 'soc', 71, '{}');
  analysis.run('k2', '{}', llm({}), 'B', 'soc', 71, '{}');
  analysis.run('h1', '{}', llm({}), 'C', 'it_support', 40, '{}');
  db.exec("INSERT INTO runs VALUES ('r1', '2026-10-17T07:30:00+00:00', '2026-10-17T08:30:00+00:00', 'scheduler', 'ok');");
  db.exec("INSERT INTO llm_calls VALUES ('2026-10-17T07:40:00+00:00', '2026-10-17', 'w1', 'openai-luna', 'gpt-6-luna', 1, 2000, 1000, 600);");
  db.exec("INSERT INTO llm_usage VALUES ('2026-10-17', 1);");
  db.close();
  const tracker = new DatabaseSync(join(dir, 'tracker.db'));
  tracker.exec(`CREATE TABLE applications (job_id TEXT PRIMARY KEY, status TEXT NOT NULL, cv_version TEXT, applied_at TEXT, next_action TEXT,
      next_action_date TEXT, notes TEXT, updated_at TEXT NOT NULL);
    INSERT INTO applications VALUES ('w2', 'applied', 'CV-1', '2026-10-12', 'follow up', '2026-10-20', 'private note', '2026-10-12');
    INSERT INTO applications VALUES ('h1', 'hidden', NULL, NULL, NULL, NULL, NULL, '2026-10-15');`);
  tracker.close();
  writeFileSync(join(dir, 'config.yaml'), [
    'run:', '  timezone: Europe/Warsaw', '  required_country: US',
    'llm:', '  max_calls_per_day: 300', '  providers:',
    '    - {name: openai-luna, base_url: "https://api.openai.com/v1", api_key_env: OPENAI_API_KEY, model: gpt-6-luna}', '',
  ].join('\n'));
  writeFileSync(join(dir, '.env'), 'GEMINI_API_KEY=gm-test\nexport OPENAI_API_KEY="sk-test-1234567890"\n');
  writeFileSync(join(dir, 'profile.yaml'), 'skills: [linux, networking]\n');
  settings = {
    host: '127.0.0.1', port: 0, dataDir: dir, configPath: join(dir, 'config.yaml'),
    observerConfigPath: join(dir, 'observer.yaml'), webDist: dir, dailyAt: '09:30',
    qdrantUrl: 'http://127.0.0.1:1', modelDir: dir, observerDataDir: dir,
  };
});

afterAll(() => rmSync(dir, { recursive: true, force: true }));

describe('guards', () => {
  it('reads the country from the Cloudflare trace like JobRadar', () => {
    expect(parseTrace('fl=1\nip=1.2.3.4\nloc=us\n')).toBe('US');
    expect(parseTrace('loc=XX\n')).toBeNull();
    expect(parseTrace('loc=T1\n')).toBeNull();
    expect(parseTrace('nothing')).toBeNull();
  });

  it('reads one key from the .env and never shows a key in errors', () => {
    expect(readEnvValue(join(dir, '.env'), 'OPENAI_API_KEY')).toBe('sk-test-1234567890');
    expect(readEnvValue(join(dir, '.env'), 'MISSING')).toBeNull();
    expect(readEnvValue(join(dir, 'nope.env'), 'OPENAI_API_KEY')).toBeNull();
    expect(redact('Incorrect API key provided: sk-proj-abcdef123456.')).toBe('Incorrect API key provided: sk-….');
    expect(failureText(Object.assign(new Error('x'), { status: 429, code: 'insufficient_quota' }))).toMatch(/credit is used up/);
    expect(failureText(Object.assign(new Error('bad key sk-abcdefghijk'), { status: 401 }))).toBe('The provider refused the key (401).');
  });

  it('lets only the local page ask', () => {
    expect(() => assertLocalPage('127.0.0.1:8770', undefined)).not.toThrow();
    expect(() => assertLocalPage('localhost:8770', 'http://localhost:8770')).not.toThrow();
    expect(() => assertLocalPage('127.0.0.1:5173', 'http://127.0.0.1:5173')).not.toThrow();
    expect(() => assertLocalPage('127.0.0.1:8770', 'https://evil.example')).toThrow();
    expect(() => assertLocalPage('evil.example:8770', undefined)).toThrow();
    expect(() => assertLocalPage(undefined, undefined)).toThrow();
    expect(() => assertLocalPage('127.0.0.1:8770', 'null')).toThrow();
  });
});

describe('tools over JobRadar data', () => {
  let jobs: ReadonlyDb;
  let tracker: ReadonlyDb;
  let deps: ToolDeps;
  let steps: string[];
  const run = async (name: string, args: Record<string, unknown>) => {
    const found = buildTools(deps).find((item) => item.name === name)!;
    return JSON.parse(String(await found.invoke(args))) as Record<string, any>;
  };

  beforeEach(() => {
    jobs = new ReadonlyDb(join(dir, 'jobradar.db'));
    tracker = new ReadonlyDb(join(dir, 'tracker.db'));
    steps = [];
    deps = {
      data: new JobradarData(jobs, tracker, join(dir, 'profile.yaml')),
      refs: new RefBook(),
      now: () => NOW,
      search: async () => [{ id: 'k1', similarity: 0.91 }, { id: 'h1', similarity: 0.5 }],
      runs: () => [],
      costs: () => { throw new Error('not in this test'); },
      linkedin: () => { throw new Error('not in this test'); },
      nextDailyRun: () => '2026-10-18T07:30:00.000Z',
      onStep: (step) => steps.push(step.label),
    };
  });

  it('matches cities with or without Polish marks and in English', () => {
    expect(cityMatches('Warszawa', 'Warsaw')).toBe(true);
    expect(cityMatches('Kraków', 'krakow')).toBe(true);
    expect(cityMatches('Łódź', 'Lodz')).toBe(true);
    expect(cityMatches('Gdańsk', 'Warsaw')).toBe(false);
  });

  it('finds roles by filters, counts them all and leaves out copies and hidden roles', async () => {
    const all = await run('find_roles', {});
    expect(all.total_matching).toBe(3); // k2 is a copy of k1, h1 is hidden
    const warsaw = await run('find_roles', { city: 'Warsaw', min_score: 60 });
    expect(warsaw.roles.map((role: any) => role.title)).toEqual(['Linux Administrator', 'NOC Engineer']);
    expect(warsaw.roles[0]).toMatchObject({ ref: 'R1', score: 82, salary: '9000–12000 PLN/month', welcomes_foreigners: true });
    // Refs stay the same for the whole question: the first call already named w2 R3 (after k1).
    expect(warsaw.roles[1]).toMatchObject({ ref: 'R3', tracker: 'applied', polish: 'required' });
    expect((await run('find_roles', { applied: 'no', city: 'Warszawa' })).total_matching).toBe(1);
    expect((await run('find_roles', { seen_within_days: 3 })).total_matching).toBe(2);
    expect((await run('find_roles', { text_contains: 'wizy' })).roles[0].ref).toBe('R1');
    expect((await run('find_roles', { include_hidden: true })).total_matching).toBe(4);
    expect(steps[1]).toBe('filtered roles: min score 60, city Warsaw'); // in the schema's order
  });

  it('counts by a field and by skills', async () => {
    const byCity = await run('count_roles', { group_by: 'city' });
    expect(byCity.groups).toEqual([{ value: 'Warszawa', roles: 2, avg_score: 73 }, { value: 'Kraków', roles: 1, avg_score: 71 }]);
    const missing = await run('count_roles', { group_by: 'missing_skill', min_score: 50 });
    expect(missing.groups[0]).toEqual({ value: 'ansible', roles: 3, avg_score: 72 });
  });

  it('searches by meaning, reads details by ref and cites refs in order', async () => {
    const found = await run('search_by_meaning', { query: 'security monitoring' });
    expect(found.roles).toHaveLength(1); // h1 is hidden
    expect(found.roles[0]).toMatchObject({ ref: 'R1', title: 'SOC Analyst', similarity: 0.91 });
    const details = await run('role_details', { ref: '[R1]' });
    expect(details).toMatchObject({ title: 'SOC Analyst', work_mode: 'onsite', description: 'SIEM, incident response.' });
    expect((await run('role_details', { ref: 'R9' })).error).toMatch(/No role R9/);
    await run('find_roles', { city: 'Warsaw' });
    expect(deps.refs.cited('Best: [R2], then [R1] and [R2] again, [R7] is unknown').map((role) => role.id)).toEqual(['w1', 'k1']);
    // Known refs written bare or in bold become [R1]; unknown ones and words like "R2D2" stay.
    expect(deps.refs.normalize('**R1** fits; R2 too, not R7 or R2D2 or [R1].')).toBe('[R1] fits; [R2] too, not R7 or R2D2 or [R1].');
  });

  it('finds the last run with a status, not just the newest run', async () => {
    const summary = (id: string, status: string, reason: string) =>
      ({ id, trigger: 'scheduler', startedAt: `2026-10-${id}T07:30:00+00:00`, finishedAt: null, status, reason, durationMs: 3_600_000, newJobs: 5, sources: [] }) as unknown as RunSummary;
    deps.runs = () => [summary('17', 'ok', ''), summary('16', 'partial', 'LinkedIn rate limited (429)'), summary('15', 'partial', 'Hexjobs failed')];
    deps.costs = () => ({ today: { usd: 0.01, calls: 3, cap: 300 }, month: { usd: 1, projectedUsd: 3 }, credit: { leftUsd: 4 }, perJobUsd: 0.0008, ask: { usd: 0.002 } }) as unknown as Costs;
    deps.linkedin = () => ({ enabled: true, nextTick: null, pausedUntil: null, reason: '', today: { ticks: 1, new: 0, blocked: 0 } }) as unknown as LinkedInTicks;
    const partial = await run('runs_and_costs', { status: 'partial', runs: 1 });
    expect(partial.runs).toEqual([expect.objectContaining({ status: 'partial', reason: 'LinkedIn rate limited (429)', minutes: 60 })]);
    expect((await run('runs_and_costs', {})).runs).toHaveLength(3);
    expect(partial.llm_costs_usd).toMatchObject({ month: 1, credit_left: 4, ask_jobradar_total: 0.002 });
  });

  it('reads his tracker without the notes and his profile', async () => {
    const tracked = await run('my_applications', {});
    expect(tracked.counts).toEqual({ applied: 1, hidden: 1 });
    expect(tracked.applications).toHaveLength(1);
    expect(JSON.stringify(tracked)).not.toContain('private note');
    expect((await run('my_profile', {})).profile).toContain('linux');
  });
});

describe('agent loop', () => {
  const echo = buildTools({
    data: { roles: () => [] } as unknown as JobradarData,
    refs: new RefBook(),
    now: () => NOW,
    search: async () => [],
    runs: () => [],
    costs: () => { throw new Error('unused'); },
    linkedin: () => { throw new Error('unused'); },
    nextDailyRun: () => '',
    onStep: () => {},
  });

  it('runs tools until the model answers and counts every call', async () => {
    const model = new ScriptedModel([callTool('find_roles', { min_score: 60 }), say('Nothing at 60+.')]);
    const calls: number[] = [];
    const result = await runAgent({ system: 's', question: 'q', model, tools: echo, maxCalls: 6, beforeCall: () => {}, afterCall: (u) => calls.push(u.inputTokens ?? 0) });
    expect(result).toEqual({ answer: 'Nothing at 60+.', calls: 2 });
    expect(calls).toEqual([10_000, 10_000]);
    const second = model.sent[1].messages;
    expect(second.at(-1)?.getType()).toBe('tool');
    expect(String(second.at(-1)?.content)).toContain('"total_matching":0');
  });

  it('makes the last allowed call answer without tools', async () => {
    const model = new ScriptedModel([callTool('find_roles', {}), callTool('find_roles', {}, 'b'), say('Here is what I have.')]);
    const result = await runAgent({ system: 's', question: 'q', model, tools: echo, maxCalls: 3, beforeCall: () => {}, afterCall: () => {} });
    expect(result.answer).toBe('Here is what I have.');
    expect(model.sent.map((item) => item.toolChoice)).toEqual([undefined, undefined, 'none']);
  });

  it('passes bad arguments back to the model as an error', async () => {
    const model = new ScriptedModel([callTool('count_roles', { group_by: 'planet' }), say('Sorry.')]);
    await runAgent({ system: 's', question: 'q', model, tools: echo, maxCalls: 4, beforeCall: () => {}, afterCall: () => {} });
    expect(String(model.sent[1].messages.at(-1)?.content)).toContain('error');
  });

  it('stops before a call when the budget says so', async () => {
    const model = new ScriptedModel([say('never')]);
    await expect(
      runAgent({ system: 's', question: 'q', model, tools: echo, maxCalls: 4, beforeCall: () => { throw new Error('budget'); }, afterCall: () => {} }),
    ).rejects.toThrow('budget');
    expect(model.sent).toHaveLength(0);
  });
});

describe('the OpenAI request LangChain sends', () => {
  const provider = { name: 'openai-luna', model: 'gpt-6-luna', baseUrl: 'https://api.openai.com/v1', apiKeyEnv: 'OPENAI_API_KEY', reasoningEffort: null };
  const response = (output: unknown[]) => ({
    id: 'resp_1', object: 'response', created_at: 0, status: 'completed', model: 'gpt-6-luna', output,
    usage: { input_tokens: 1000, output_tokens: 100, total_tokens: 1100, input_tokens_details: { cached_tokens: 0 }, output_tokens_details: { reasoning_tokens: 60 } },
  });

  it('uses the stateless Responses API, passes the reasoning back and ends without tools', async () => {
    const bodies: Record<string, any>[] = [];
    const urls: string[] = [];
    const replies = [
      response([
        { type: 'reasoning', id: 'rs_1', summary: [], encrypted_content: 'ENCRYPTED' },
        { type: 'function_call', id: 'fc_1', call_id: 'call_1', name: 'find_roles', arguments: '{"min_score":60}', status: 'completed' },
      ]),
      response([{ type: 'message', id: 'msg_1', role: 'assistant', status: 'completed', content: [{ type: 'output_text', text: 'None at 60+.', annotations: [] }] }]),
    ];
    const fakeFetch = (async (url: string | URL | Request, init?: RequestInit) => {
      urls.push(String(url));
      bodies.push(JSON.parse(String(init?.body)));
      return new Response(JSON.stringify(replies.shift()), { status: 200, headers: { 'content-type': 'application/json' } });
    }) as typeof fetch;
    const { chatModel } = await import('../src/ask/ask.service');
    const model = chatModel({ provider, apiKey: 'sk-test-0000000000', reasoningEffort: 'low' }, fakeFetch);
    const tools = buildTools({
      data: { roles: () => [] } as unknown as JobradarData, refs: new RefBook(), now: () => NOW, search: async () => [], runs: () => [],
      costs: () => { throw new Error('unused'); }, linkedin: () => { throw new Error('unused'); }, nextDailyRun: () => '', onStep: () => {},
    });
    const usages: unknown[] = [];
    const result = await runAgent({ system: 'sys', question: 'Any 60+ roles?', model, tools, maxCalls: 2, beforeCall: () => {}, afterCall: (u) => usages.push(u) });

    expect(result.answer).toBe('None at 60+.');
    expect(urls.every((url) => url === 'https://api.openai.com/v1/responses')).toBe(true);
    const [first, second] = bodies;
    expect(first).toMatchObject({ model: 'gpt-6-luna', store: false, include: ['reasoning.encrypted_content'], reasoning: { effort: 'low' } });
    expect(first.tools.map((item: any) => item.name)).toContain('find_roles');
    expect(first.temperature).toBeUndefined();
    expect(first.tool_choice).toBeUndefined();
    // Second (last) turn: no more tools allowed, the reasoning and the tool result travel along.
    expect(second.tool_choice).toBe('none');
    expect(second.store).toBe(false);
    const types = second.input.map((item: any) => item.type ?? item.role);
    expect(types).toEqual(expect.arrayContaining(['reasoning', 'function_call', 'function_call_output']));
    expect(second.input.find((item: any) => item.type === 'reasoning').encrypted_content).toBe('ENCRYPTED');
    // Stateless: the turn's output items go back inline (as OpenAI's store=false guide does), not as references.
    expect(second.input.some((item: any) => item.type === 'item_reference')).toBe(false);
    expect(second.previous_response_id).toBeUndefined();
    expect(usages[0]).toEqual({ inputTokens: 1000, outputTokens: 100, reasoningTokens: 60 });
  });
});

describe('ask service', () => {
  let store: QuestionStore;
  let observer: ObserverService;
  let country: string | null;
  let replies: AIMessage[];
  let made: number;
  let service: AskService;
  let lastModel: ScriptedModel | null;
  let kitPrompts: string[];

  beforeEach(() => {
    rmSync(join(dir, 'questions.db'), { force: true });
    rmSync(join(dir, 'questions.db-wal'), { force: true });
    rmSync(join(dir, 'questions.db-shm'), { force: true });
    writeFileSync(join(dir, 'observer.yaml'), 'ask:\n  max_questions_per_day: 2\n  max_usd_per_day: 0.05\ntelegram:\n  chat_id: 4242\n');
    store = new QuestionStore(join(dir, 'questions.db'));
    observer = new ObserverService(settings, () => NOW, store);
    country = 'US';
    made = 0;
    lastModel = null;
    kitPrompts = [];
    const parts: AskParts = {
      country: async () => country,
      model: ({ apiKey }) => {
        made += 1;
        expect(apiKey).toBe('sk-test-1234567890');
        lastModel = new ScriptedModel(replies);
        return lastModel;
      },
      writer: () => ({
        write: async (_system, user) => {
          kitPrompts.push(user);
          return { content: KIT_CONTENT, usage: { inputTokens: 4000, outputTokens: 1500, reasoningTokens: 500 } };
        },
      }),
    };
    const searcher = { search: async () => ({ hits: [] }) } as unknown as SearchService;
    service = new AskService(settings, () => NOW, parts, store, observer, searcher);
    service.onModuleInit();
  });

  it('follows up: earlier turns go to the model and their refs keep their roles', async () => {
    writeFileSync(join(dir, 'observer.yaml'), 'ask:\n  max_questions_per_day: 5\n  max_usd_per_day: 0.05\n');
    replies = [callTool('find_roles', { city: 'Warsaw', min_score: 80 }), say('One: [R1].')];
    const first = service.ask('Best role in Warsaw?');
    await service.idle();
    expect(service.get(first.id).roles.map((role) => role.id)).toEqual(['w1']);
    replies = [callTool('role_details', { ref: 'R1' }), say('[R1] runs Linux servers; it lists [R2] nowhere.')];
    const second = service.ask('What does it need?', { parentId: first.id });
    await service.idle();
    const done = service.get(second.id);
    expect(done).toMatchObject({ status: 'done', parentId: first.id, source: 'page' });
    expect(done.history?.map((turn) => turn.question)).toEqual(['Best role in Warsaw?']);
    expect(done.roles.map((role) => [role.ref, role.id])).toEqual([['R1', 'w1']]);
    const sent = lastModel!.sent[0].messages.map((message) => [message.getType(), String(message.content)]);
    expect(sent.slice(1, 4)).toEqual([['human', 'Best role in Warsaw?'], ['ai', 'One: [R1].'], ['human', 'What does it need?']]);
    expect(String(lastModel!.sent[1].messages.at(-1)?.content)).toContain('Runs Linux servers.'); // role_details on the seeded R1
    expect(() => service.ask('again?', { parentId: 'nope' })).toThrow(/no answer/);
  });

  it('writes an apply kit from the profile and the post, stores it and counts its cost', async () => {
    const apply = new ApplyService(() => NOW, store, service, observer);
    expect(apply.kit('w1')).toBeNull();
    const kit = await apply.makeKit('w1');
    expect(kit).toMatchObject({ jobId: 'w1', title: 'Linux Administrator', model: 'gpt-6-luna', content: KIT_CONTENT });
    // 4k in x $0.10 + 1.5k out x $0.50 per million = $0.00115
    expect(kit.usd).toBeCloseTo(0.00115, 8);
    expect(kitPrompts[0]).toContain('skills: [linux, networking]');
    expect(kitPrompts[0]).toContain('Wspieramy wizy.');
    expect(kitPrompts[0]).toContain('Missing skills: ansible; terraform');
    expect(apply.kitIds()).toEqual(['w1']);
    expect(apply.kit('w1')?.content.cv_version).toBe('CV-1');
    expect(observer.costs(3).ask.calls).toBe(1);
    expect(service.overview().today.usd).toBeCloseTo(0.00115, 8);
    await expect(apply.makeKit('missing')).rejects.toThrow(/No role missing/);
    country = 'IR';
    await expect(apply.makeKit('w2')).rejects.toThrow('The public IP is IR, not US: nothing was sent.');
    expect(kitPrompts).toHaveLength(1);
  });

  it('answers Telegram messages from his chat only, with follow-ups and links', async () => {
    writeFileSync(join(dir, 'observer.yaml'), 'ask:\n  max_questions_per_day: 5\n  max_usd_per_day: 0.05\ntelegram:\n  chat_id: 4242\n');
    writeFileSync(join(dir, 'telegram.env'), 'TELEGRAM_BOT_TOKEN=123456789:AAtesttokentesttokentesttokentest\n');
    rmSync(join(dir, 'telegram-offset.json'), { force: true });
    const calls: { method: string; body: Record<string, any> }[] = [];
    let inbox: unknown[] = [];
    const fakeFetch = (async (url: string | URL | Request, init?: RequestInit) => {
      const method = String(url).split('/').pop()!;
      const body = JSON.parse(String(init?.body ?? '{}'));
      calls.push({ method, body });
      let result: unknown = true;
      if (method === 'getUpdates') {
        if (body.offset === -1) result = [{ update_id: 9, message: { message_id: 1, text: 'old message', chat: { id: 4242 } } }];
        else {
          result = inbox;
          inbox = [];
        }
      }
      return new Response(JSON.stringify({ ok: true, result }), { status: 200 });
    }) as typeof fetch;
    const { TelegramService } = await import('../src/ask/telegram.service');
    const telegram = new TelegramService(
      { run: false, fetch: fakeFetch, tokenPath: join(dir, 'telegram.env'), offsetPath: join(dir, 'telegram-offset.json'), sleep: async () => {} },
      service,
    );
    expect(telegram.status()).toMatchObject({ enabled: true, ready: true, chatId: '4242' });
    inbox = [
      { update_id: 10, message: { message_id: 2, text: 'Best role in Warsaw?', chat: { id: 4242 } } },
      { update_id: 11, message: { message_id: 3, text: 'spam', chat: { id: 999 } } },
    ];
    replies = [callTool('find_roles', { city: 'Warsaw', min_score: 80 }), say('**Top:**\n- [R1] Linux & Ansible')];
    expect(await telegram.tick(0)).toBe(0);
    // The old message from before Ask was on is skipped; the next poll starts after it.
    expect(calls.filter((call) => call.method === 'getUpdates').map((call) => call.body.offset)).toEqual([-1, 10]);
    const sent = calls.filter((call) => call.method === 'sendMessage');
    expect(sent).toHaveLength(1); // nothing for the other chat
    expect(sent[0].body.chat_id).toBe('4242');
    expect(sent[0].body.text).toContain('<b>Top:</b>\n• [1] Linux &amp; Ansible');
    expect(sent[0].body.text).toContain('1. <a href="https://example.test/w1">Linux Administrator</a> · Acme, Warszawa · 82');
    inbox = [{ update_id: 12, message: { message_id: 4, text: 'and its salary?', chat: { id: 4242 } } }];
    replies = [say('9000–12000 PLN a month for [R1].')];
    await telegram.tick(0);
    const followUp = service.lastFrom('telegram')!;
    expect(followUp).toMatchObject({ question: 'and its salary?', source: 'telegram', status: 'done' });
    expect(followUp.parentId).not.toBeNull();
    expect(JSON.stringify(calls)).not.toContain('AAtesttoken'); // the token is only in the URL
  });

  it('answers, cites the roles and adds the calls to the costs', async () => {
    replies = [callTool('find_roles', { city: 'Warsaw' }), say('Two in Warsaw: [R1] and [R2].')];
    const started = service.ask('  Which roles are in Warsaw?  ');
    expect(started.status).toBe('running');
    expect(() => service.ask('another one')).toThrow(/One question at a time/);
    await service.idle();
    const done = service.get(started.id);
    expect(done).toMatchObject({ status: 'done', question: 'Which roles are in Warsaw?', answer: 'Two in Warsaw: [R1] and [R2].', modelCalls: 2, model: 'gpt-6-luna' });
    expect(done.roles.map((role) => [role.ref, role.id, role.applied])).toEqual([['R1', 'w1', false], ['R2', 'w2', true]]);
    expect(done.steps).toHaveLength(1);
    // 2 calls x (10k in x $0.10 + 2k out x $0.50) per million = $0.004
    expect(done.usd).toBeCloseTo(0.004, 8);
    const overview = service.overview();
    expect(overview.today).toMatchObject({ questions: 1, maxQuestions: 2, maxUsd: 0.05 });
    expect(overview.today.usd).toBeCloseTo(0.004, 8);
    const costs = observer.costs(3);
    expect(costs.ask).toMatchObject({ calls: 2 });
    expect(costs.ask.todayUsd).toBeCloseTo(0.004, 8);
    expect(costs.today.calls).toBe(1); // JobRadar's own counter
    expect(costs.today.usd).toBeCloseTo(0.0007 + 0.004, 8);
    expect(costs.providers.map((item) => item.provider).sort()).toEqual(['ask', 'openai-luna']);
    expect(costs.perJobUsd).toBeCloseTo(0.0007, 8);
  });

  it('sends nothing when the IP is not in the required country', async () => {
    country = 'IR';
    replies = [say('never')];
    const started = service.ask('Anything new?');
    await service.idle();
    expect(service.get(started.id)).toMatchObject({ status: 'refused', error: 'The public IP is IR, not US: nothing was sent.', modelCalls: 0 });
    expect(made).toBe(0);
    expect(service.overview().today.questions).toBe(0); // refused questions are free and do not count
  });

  it('keeps to the daily question limit and the daily budget', async () => {
    replies = [say('one'), say('two')];
    service.ask('first question');
    await service.idle();
    service.ask('second question');
    await service.idle();
    expect(() => service.ask('third question')).toThrow(/limit of 2 questions/);
    writeFileSync(join(dir, 'observer.yaml'), 'ask:\n  max_questions_per_day: 10\n  max_usd_per_day: 0.003\n');
    expect(() => service.ask('fourth question')).toThrow("Today's Ask budget of $0.003 is spent (ask.max_usd_per_day).");
  });

  it('marks a question left running by a restart as failed', () => {
    store.insert({ id: 'old', askedAt: '2026-10-17T11:00:00+00:00', day: '2026-10-17', question: 'q?', model: null });
    service.onModuleInit();
    expect(store.get('old')).toMatchObject({ status: 'failed' });
  });

  it('refuses empty and overlong questions', () => {
    expect(() => service.ask('  ')).toThrow(/Write a question/);
    expect(() => service.ask('x'.repeat(501))).toThrow(/under 500/);
    expect(() => service.ask(42)).toThrow(/Write a question/);
  });
});

describe('digest and reminders', () => {
  let jobs: ReadonlyDb;
  let tracker: ReadonlyDb;
  let data: JobradarData;
  beforeEach(() => {
    jobs = new ReadonlyDb(join(dir, 'jobradar.db'));
    tracker = new ReadonlyDb(join(dir, 'tracker.db'));
    data = new JobradarData(jobs, tracker, join(dir, 'profile.yaml'));
  });

  it('reads expiry dates, also next to raw_json that is not JSON', () => {
    const roles = new Map(data.roles().map((role) => [role.id, role]));
    expect(roles.get('w1')?.expiresAt).toBe('2026-10-18T21:59:59Z');
    expect(roles.get('k1')?.expiresAt).toBeNull();
  });

  it('reminds of good roles closing soon and of applications to follow up, once per stage', () => {
    const reminders = buildReminders({ roles: data.roles(), applications: data.applications(), now: NOW, minScore: 75 });
    // w1 (82) ends tomorrow; h1 ends too but he hid it and it scores 40.
    expect(reminders.closingSoon.map((role) => [role.id, role.daysLeft])).toEqual([['w1', 1]]);
    // w2 was applied on 10-12: 5 days ago, but its next-action date 10-20 is not due yet.
    expect(reminders.followUps).toEqual([]);
    const later = followUps(data.applications(), new Date('2026-10-20T09:00:00Z'));
    expect(later).toEqual([expect.objectContaining({ id: 'w2', stage: 0, nextAction: 'follow up', title: 'NOC Engineer' })]);
    const plain: Application[] = [{ jobId: 'x', status: 'applied', appliedAt: '2026-10-01', nextAction: null, nextActionDate: null, role: null }];
    expect(followUps(plain, NOW)).toEqual([expect.objectContaining({ id: 'x', stage: 14, days: 16, title: 'A role no longer in JobRadar' })]);
    expect(followUps([{ ...plain[0], appliedAt: '2026-10-09' }], NOW)[0].stage).toBe(7);
    expect(followUps([{ ...plain[0], appliedAt: '2026-10-14' }], NOW)).toEqual([]);
    expect(followUps([{ ...plain[0], status: 'interview' }], NOW)).toEqual([]);
    // A bare date runs through that day: on the evening of 10-17, "2026-10-18" closes tomorrow.
    expect(daysUntil('2026-10-18', new Date('2026-10-17T19:34:00Z'))).toBe(1);
    expect(daysUntil('2026-10-17', new Date('2026-10-17T19:34:00Z'))).toBe(0);
    expect(daysUntil('2026-10-19T21:59:59.999999Z', new Date('2026-10-17T19:34:00Z'))).toBe(2);
  });

  it('keeps to the follow-ups worth doing: a good score or a next step he set, best first', () => {
    const role = (id: string, score: number | null) => ({ id, title: `Role ${id}`, company: 'Acme', url: `https://x/${id}`, score }) as unknown as Application['role'];
    const app = (id: string, score: number | null, extra: Partial<Application> = {}): Application => ({
      jobId: id, status: 'applied', appliedAt: '2026-10-01', nextAction: null, nextActionDate: null, role: role(id, score), ...extra,
    });
    const applications = [app('low', 60), app('good', 80), app('best', 92), app('step', 40, { nextAction: 'call back', nextActionDate: '2026-10-16' }), app('gone', null)];
    const reminders = buildReminders({ roles: [], applications, now: NOW, minScore: 75 });
    expect(reminders.followUps.map((item) => [item.id, item.score])).toEqual([['best', 92], ['good', 80], ['step', 40]]);
    // The rest are counted, not listed (on 2026-11-02: 318 follow-ups, 56 of them at 75+).
    expect(reminders.followUpsMore).toBe(2);
    expect(reminders.followUpsDone).toBe(0);
  });

  it('leaves out a follow-up marked done, until its next stage', () => {
    const plain: Application = { jobId: 'x', status: 'applied', appliedAt: '2026-10-09', nextAction: null, nextActionDate: null, role: { id: 'x', title: 'T', company: null, url: null, score: 90 } as unknown as Application['role'] };
    const done = new Set(['x:7']);
    const now = buildReminders({ roles: [], applications: [plain], now: NOW, minScore: 75, done });
    expect(now.followUps).toEqual([]);
    expect(now.followUpsDone).toBe(1);
    // A week later it is the 14-day follow-up: a new one.
    const later = buildReminders({ roles: [], applications: [plain], now: new Date('2026-10-24T12:00:00Z'), minScore: 75, done });
    expect(later.followUps.map((item) => [item.id, item.stage])).toEqual([['x', 14]]);
  });

  it('stores done follow-ups in its own database', () => {
    const own = new QuestionStore(join(dir, 'done-test.db'));
    own.markFollowUpDone('job-1', 7, '2026-10-17T12:00:00+00:00');
    own.markFollowUpDone('job-1', 7, '2026-10-17T12:05:00+00:00'); // twice is once
    own.markFollowUpDone('job-2', 14, '2026-10-17T12:00:00+00:00');
    expect([...own.doneFollowUps()].sort()).toEqual(['job-1:7', 'job-2:14']);
    own.unmarkFollowUpDone('job-1', 7);
    expect([...own.doneFollowUps()]).toEqual(['job-2:14']);
  });

  it('sums up the week', () => {
    const costs = buildCosts({ usage: [], groups: [], today: '2026-10-17', cap: 300, days: 7 });
    const ticks = [
      { id: 't1', startedAt: '2026-10-17T10:00:00+00:00', status: 'ok', blocked: false, new: 17, query: 'a' },
      { id: 't2', startedAt: '2026-10-16T10:00:00+00:00', status: 'ok', blocked: true, new: 0, query: 'b' },
    ];
    const runs = [{ id: 'r1', startedAt: '2026-10-17T07:30:00+00:00', status: 'ok' } as unknown as RunSummary];
    const digest = buildDigest({ roles: data.roles(), applications: data.applications(), runs, ticks, costs, now: NOW, days: 7, minScore: 75 });
    expect(digest.best.map((role) => role.id)).toEqual(['w1']); // k1 is 71; w2 (applied) was seen just before the week
    expect(digest.counts).toEqual({ new60: 2, new75: 1, inbox60: 2, inbox75: 1, appliedThisWeek: 1, appliedTotal: 1 });
    expect(digest.linkedin).toEqual({ ticks: 2, new: 17, blocked: 1 });
    expect(digest.runs).toMatchObject({ total: 1, ok: 1 });
    expect(digest.closingSoon.map((role) => role.id)).toEqual(['w1']);
  });
});

describe('credit pace', () => {
  it('averages the last 7 full days and says how many days the credit lasts', () => {
    const groups = ['2026-10-14', '2026-10-15', '2026-10-16'].map((day) => ({ day, provider: 'openai-luna', model: 'gpt-6-luna', calls: 100, answered: 100, inputTokens: 1_000_000, outputTokens: 200_000, reasoningTokens: 0 }));
    // Each of those days costs $0.10 + $0.10 = $0.20; today (10-17) is left out of the pace.
    groups.push({ ...groups[0], day: '2026-10-17' });
    const costs = buildCosts({ usage: [], groups, today: '2026-10-17', cap: 300, days: 7, checkpoint: { creditUsd: 5, usedUsd: 0.5, checkedAt: '2026-10-13T10:00:00+00:00', day: '2026-10-13', sameDayAfterUsd: 0 } });
    // 7 full days 10-10..10-16, paid since 10-11: 6 days, $0.60 in all.
    expect(costs.credit.perDayUsd).toBeCloseTo(0.1, 8);
    expect(costs.credit.leftUsd).toBeCloseTo(5 - 0.5 - 0.8, 8);
    expect(costs.credit.daysLeft).toBeCloseTo(37, 6);
  });
});

describe('apply kit request', () => {
  it('asks OpenAI for the kit as strict JSON, statelessly', async () => {
    const bodies: Record<string, any>[] = [];
    const fakeFetch = (async (_url: string | URL | Request, init?: RequestInit) => {
      bodies.push(JSON.parse(String(init?.body)));
      const output = [{ type: 'message', id: 'msg_1', role: 'assistant', status: 'completed', content: [{ type: 'output_text', text: JSON.stringify(KIT_CONTENT), annotations: [] }] }];
      return new Response(
        JSON.stringify({ id: 'resp_1', object: 'response', created_at: 0, status: 'completed', model: 'gpt-6-luna', output, usage: { input_tokens: 3000, output_tokens: 900, total_tokens: 3900, output_tokens_details: { reasoning_tokens: 300 } } }),
        { status: 200, headers: { 'content-type': 'application/json' } },
      );
    }) as typeof fetch;
    const { kitWriter } = await import('../src/ask/ask.service');
    const provider = { name: 'openai-luna', model: 'gpt-6-luna', baseUrl: 'https://api.openai.com/v1', apiKeyEnv: 'OPENAI_API_KEY', reasoningEffort: null };
    const result = await kitWriter({ provider, apiKey: 'sk-test-0000000000', reasoningEffort: 'low' }, fakeFetch).write('system text', 'user text');
    expect(result).toEqual({ content: KIT_CONTENT, usage: { inputTokens: 3000, outputTokens: 900, reasoningTokens: 300 } });
    const body = bodies[0];
    expect(body).toMatchObject({ model: 'gpt-6-luna', store: false, reasoning: { effort: 'low' } });
    expect(body.text.format).toMatchObject({ type: 'json_schema', name: 'apply_kit', strict: true });
    expect(body.text.format.schema.required).toEqual(expect.arrayContaining(['cover_letter', 'gaps', 'work_permit_note']));
    expect(body.text.format.schema.additionalProperties).toBe(false);
    expect(body.tools).toBeUndefined();
  });
});

describe('telegram answer', () => {
  const record = (answer: string, roles: AskRecord['roles']): AskRecord => ({
    id: 'q', askedAt: '', question: 'q', status: 'done', answer, error: null, steps: [], roles, modelCalls: 2, usd: 0.0012, model: 'gpt-6-luna', finishedAt: '', parentId: null, source: 'telegram',
  });

  it('numbers the cited roles, escapes HTML and keeps within Telegram size', async () => {
    const { telegramAnswer } = await import('../src/ask/telegram.service');
    const role = { ref: 'R4', id: 'w1', title: 'Admin <Linux>', company: 'A&B', city: 'Kraków', source: 'hexjobs', url: 'https://x.test/?a=1&b="2"', score: 80, stage: 'A', applied: true };
    const text = telegramAnswer(record('See [R4] and [R9].', [role]));
    expect(text).toContain('See [1] and .');
    expect(text).toContain('1. <a href="https://x.test/?a=1&amp;b=&quot;2&quot;">Admin &lt;Linux&gt;</a> · A&amp;B, Kraków · 80 · applied');
    expect(text).toContain('<i>2 model calls · $0.0012</i>');
    expect(telegramAnswer(record('x'.repeat(9000), [role])).length).toBeLessThanOrEqual(4096);
    expect(telegramAnswer({ ...record('', []), status: 'refused', error: 'The public IP is IR & off' })).toBe('⚠️ The public IP is IR &amp; off');
  });
});

describe('multi-country Ask filters and Apply Kit prompt', () => {
  it('filters by country code/name and European sources, and includes Country in kitPrompt', async () => {
    const { applyFilters, FILTERS } = await import('../src/ask/tools');
    const { kitPrompt } = await import('../src/apply/kit');
    const base = {
      company: 'Acme', url: 'https://example.test', firstSeen: '2026-10-16T08:00:00+00:00',
      score: 80, stage: 'A', family: 'linux_admin', analysis: 'llm', workMode: 'hybrid',
      contract: null, polish: null, seniority: 'mid', yearsRequired: 2, foreignersSignal: true,
      salary: null, matchedSkills: ['linux'], missingSkills: [], matchedKeywords: [], missingKeywords: [],
      tracker: null, expiresAt: null, cvVersion: 'CV-1',
    };
    const roles = [
      { ...base, id: 'nl1', title: 'Linux Engineer', city: 'Amsterdam', country: 'NL', source: 'eures' },
      { ...base, id: 'de1', title: 'DevOps Engineer', city: 'Berlin', country: 'DE', source: 'devitjobs' },
      { ...base, id: 'se1', title: 'Sysadmin', city: 'Stockholm', country: 'SE', source: 'jobtech' },
    ];
    const dummy = { textMatches: () => new Set<string>() } as unknown as JobradarData;
    expect(applyFilters(roles, FILTERS.parse({ country: 'Netherlands' }), dummy, NOW).map((r) => r.id)).toEqual(['nl1']);
    expect(applyFilters(roles, FILTERS.parse({ country: 'de', source: 'devitjobs' }), dummy, NOW).map((r) => r.id)).toEqual(['de1']);
    expect(applyFilters(roles, FILTERS.parse({ source: 'eures' }), dummy, NOW).map((r) => r.id)).toEqual(['nl1']);

    const prompt = kitPrompt('skills: [linux]', {
      ...roles[0], summary: null, whyFit: null, redFlags: [], degree: null,
      otherLanguages: ['Dutch optional'], foreignersEvidence: 'Kennismigrant sponsor',
      scoreParts: [], description: 'Linux ops in Amsterdam.', appliedAt: null, nextAction: null, nextActionDate: null,
    });
    expect(prompt).toContain('Country: NL');
    expect(prompt).toContain('other languages: Dutch optional');
  });
});
