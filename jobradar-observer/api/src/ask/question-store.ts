import { mkdirSync } from 'node:fs';
import { dirname } from 'node:path';
import { DatabaseSync } from 'node:sqlite';

import type { CallGroup } from '../domain/costs';
import type { ApplyKitContent, AskRecord, AskRole, AskSource, AskStatus, AskStep } from '../domain/types';

/** Provider name of Ask calls in the cost tables, beside JobRadar's own providers. */
export const ASK_PROVIDER = 'ask';

/** Nest token: one store shared by Ask (writes) and the cost tables (reads). */
export const QUESTION_STORE = Symbol('QUESTION_STORE');

export interface AskCall {
  ts: string;
  day: string;
  questionId: string;
  model: string;
  answered: boolean;
  inputTokens: number | null;
  outputTokens: number | null;
  reasoningTokens: number | null;
}

interface QuestionRow {
  id: string;
  asked_at: string;
  question: string;
  status: AskStatus;
  answer: string | null;
  error: string | null;
  steps_json: string;
  roles_json: string;
  model_calls: number;
  usd: number;
  model: string | null;
  finished_at: string | null;
  parent_id: string | null;
  source: string | null;
}

/** A stored apply kit (one per role; making it again replaces it). */
export interface StoredKit {
  jobId: string;
  createdAt: string;
  model: string;
  usd: number;
  content: ApplyKitContent;
}

const SCHEMA = `
CREATE TABLE IF NOT EXISTS questions (
  id          TEXT PRIMARY KEY,
  asked_at    TEXT NOT NULL,
  day         TEXT NOT NULL,
  question    TEXT NOT NULL,
  status      TEXT NOT NULL,
  answer      TEXT,
  error       TEXT,
  steps_json  TEXT NOT NULL DEFAULT '[]',
  roles_json  TEXT NOT NULL DEFAULT '[]',
  model_calls INTEGER NOT NULL DEFAULT 0,
  usd         REAL NOT NULL DEFAULT 0,
  model       TEXT,
  finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_questions_day ON questions (day);
CREATE TABLE IF NOT EXISTS ask_calls (
  ts               TEXT NOT NULL,
  day              TEXT NOT NULL,
  question_id      TEXT NOT NULL,
  model            TEXT NOT NULL,
  answered         INTEGER NOT NULL,
  input_tokens     INTEGER,
  output_tokens    INTEGER,
  reasoning_tokens INTEGER
);
CREATE INDEX IF NOT EXISTS idx_ask_calls_day ON ask_calls (day);
CREATE TABLE IF NOT EXISTS followups_done (
  job_id  TEXT NOT NULL,
  stage   INTEGER NOT NULL,
  done_at TEXT NOT NULL,
  PRIMARY KEY (job_id, stage)
);
CREATE TABLE IF NOT EXISTS kits (
  job_id       TEXT PRIMARY KEY,
  created_at   TEXT NOT NULL,
  day          TEXT NOT NULL,
  model        TEXT NOT NULL,
  usd          REAL NOT NULL,
  content_json TEXT NOT NULL
);
`;

/** Columns added after 0.4.0, put into an existing questions.db on open. */
const ADDED_COLUMNS: [string, string][] = [
  ['parent_id', 'TEXT'],
  ['source', "TEXT NOT NULL DEFAULT 'page'"],
];

function toRecord(row: QuestionRow): AskRecord {
  return {
    id: row.id,
    askedAt: row.asked_at,
    question: row.question,
    status: row.status,
    answer: row.answer,
    error: row.error,
    steps: JSON.parse(row.steps_json) as AskStep[],
    roles: JSON.parse(row.roles_json) as AskRole[],
    modelCalls: row.model_calls,
    usd: row.usd,
    model: row.model,
    finishedAt: row.finished_at,
    parentId: row.parent_id ?? null,
    source: row.source === 'telegram' ? 'telegram' : 'page',
  };
}

/**
 * The observer's own record of Ask JobRadar: questions, answers and every model call's tokens,
 * in ~/.local/share/jobradar-observer/questions.db. JobRadar's databases stay read only.
 */
export class QuestionStore {
  private db: DatabaseSync | null = null;

  constructor(private readonly path: string) {}

  private open(): DatabaseSync {
    if (!this.db) {
      if (this.path !== ':memory:') mkdirSync(dirname(this.path), { recursive: true });
      this.db = new DatabaseSync(this.path);
      this.db.exec('PRAGMA journal_mode = WAL;');
      this.db.exec(SCHEMA);
      const columns = new Set((this.db.prepare('PRAGMA table_info(questions)').all() as { name: string }[]).map((column) => column.name));
      for (const [name, type] of ADDED_COLUMNS) if (!columns.has(name)) this.db.exec(`ALTER TABLE questions ADD COLUMN ${name} ${type}`);
    }
    return this.db;
  }

  close(): void {
    this.db?.close();
    this.db = null;
  }

  /** Questions left running by a stopped observer can never finish. */
  failInterrupted(at: string): number {
    const result = this.open()
      .prepare("UPDATE questions SET status = 'failed', error = 'The observer restarted before the answer came.', finished_at = ? WHERE status = 'running'")
      .run(at);
    return Number(result.changes);
  }

  insert(record: { id: string; askedAt: string; day: string; question: string; model: string | null; parentId?: string | null; source?: AskSource }): void {
    this.open()
      .prepare("INSERT INTO questions (id, asked_at, day, question, status, model, parent_id, source) VALUES (?, ?, ?, ?, 'running', ?, ?, ?)")
      .run(record.id, record.askedAt, record.day, record.question, record.model, record.parentId ?? null, record.source ?? 'page');
  }

  /** The newest question from one source. */
  latest(source: AskSource): AskRecord | null {
    const row = this.open().prepare('SELECT * FROM questions WHERE source = ? ORDER BY asked_at DESC, rowid DESC LIMIT 1').get(source) as QuestionRow | undefined;
    return row ? toRecord(row) : null;
  }

  saveKit(kit: StoredKit & { day: string }): void {
    this.open()
      .prepare('INSERT OR REPLACE INTO kits (job_id, created_at, day, model, usd, content_json) VALUES (?, ?, ?, ?, ?, ?)')
      .run(kit.jobId, kit.createdAt, kit.day, kit.model, kit.usd, JSON.stringify(kit.content));
  }

  kit(jobId: string): StoredKit | null {
    const row = this.open().prepare('SELECT * FROM kits WHERE job_id = ?').get(jobId) as
      | { job_id: string; created_at: string; model: string; usd: number; content_json: string }
      | undefined;
    return row ? { jobId: row.job_id, createdAt: row.created_at, model: row.model, usd: row.usd, content: JSON.parse(row.content_json) as ApplyKitContent } : null;
  }

  /** Follow-ups he marked done on the page, as "jobId:stage" (the observer's own record; JobRadar's
   * tracker is not touched). The next stage of the same application is a new follow-up. */
  doneFollowUps(): Set<string> {
    const rows = this.open().prepare('SELECT job_id, stage FROM followups_done').all() as { job_id: string; stage: number }[];
    return new Set(rows.map((row) => `${row.job_id}:${row.stage}`));
  }

  markFollowUpDone(jobId: string, stage: number, at: string): void {
    this.open().prepare('INSERT OR IGNORE INTO followups_done (job_id, stage, done_at) VALUES (?, ?, ?)').run(jobId, stage, at);
  }

  unmarkFollowUpDone(jobId: string, stage: number): void {
    this.open().prepare('DELETE FROM followups_done WHERE job_id = ? AND stage = ?').run(jobId, stage);
  }

  /** Job ids that have a kit (the page marks their buttons). */
  kitIds(): string[] {
    return (this.open().prepare('SELECT job_id FROM kits').all() as { job_id: string }[]).map((row) => row.job_id);
  }

  progress(id: string, steps: AskStep[], modelCalls: number, usd: number): void {
    this.open().prepare('UPDATE questions SET steps_json = ?, model_calls = ?, usd = ? WHERE id = ?').run(JSON.stringify(steps), modelCalls, usd, id);
  }

  finish(id: string, fields: { status: Exclude<AskStatus, 'running'>; answer?: string | null; error?: string | null; roles?: AskRole[]; finishedAt: string }): void {
    this.open()
      .prepare('UPDATE questions SET status = ?, answer = ?, error = ?, roles_json = ?, finished_at = ? WHERE id = ?')
      .run(fields.status, fields.answer ?? null, fields.error ?? null, JSON.stringify(fields.roles ?? []), fields.finishedAt, id);
  }

  get(id: string): AskRecord | null {
    const row = this.open().prepare('SELECT * FROM questions WHERE id = ?').get(id) as QuestionRow | undefined;
    return row ? toRecord(row) : null;
  }

  recent(limit: number): AskRecord[] {
    return (this.open().prepare('SELECT * FROM questions ORDER BY asked_at DESC, rowid DESC LIMIT ?').all(limit) as unknown as QuestionRow[]).map(toRecord);
  }

  running(): string | null {
    const row = this.open().prepare("SELECT id FROM questions WHERE status = 'running' ORDER BY asked_at DESC, rowid DESC LIMIT 1").get() as { id: string } | undefined;
    return row?.id ?? null;
  }

  /** Questions asked on `day`, apart from refused ones (nothing was sent for those). */
  questionsOn(day: string): number {
    const row = this.open().prepare("SELECT count(*) AS n FROM questions WHERE day = ? AND status <> 'refused'").get(day) as { n: number };
    return row.n;
  }

  addCall(call: AskCall): void {
    this.open()
      .prepare('INSERT INTO ask_calls (ts, day, question_id, model, answered, input_tokens, output_tokens, reasoning_tokens) VALUES (?, ?, ?, ?, ?, ?, ?, ?)')
      .run(call.ts, call.day, call.questionId, call.model, call.answered ? 1 : 0, call.inputTokens, call.outputTokens, call.reasoningTokens);
  }

  /** ask_calls grouped like JobRadar's llm_calls, for the cost tables. */
  callGroups(where = '1 = 1', ...params: string[]): CallGroup[] {
    return this.open()
      .prepare(
        `SELECT day, '${ASK_PROVIDER}' AS provider, model, count(*) AS calls, coalesce(sum(answered), 0) AS answered,
                coalesce(sum(input_tokens), 0) AS inputTokens, coalesce(sum(output_tokens), 0) AS outputTokens,
                coalesce(sum(reasoning_tokens), 0) AS reasoningTokens
         FROM ask_calls WHERE ${where} GROUP BY day, model`,
      )
      .all(...params) as unknown as CallGroup[];
  }
}
