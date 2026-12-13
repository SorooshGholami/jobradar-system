/**
 * Types shared by the API and the web app (the web app imports this file for types only).
 * Times are UTC ISO strings as JobRadar stores them; the browser shows them in local time.
 */

export type RunStatus = 'ok' | 'partial' | 'failed' | 'skipped' | 'running' | 'interrupted';
export type NodeStatus = 'ok' | 'warn' | 'error' | 'off' | 'idle' | 'running' | 'waiting';
export type SourceId = 'hexjobs' | 'devitjobs' | 'arbeitnow' | 'jobtech' | 'cvee' | 'meetfrank' | 'relocateme' | 'eures' | 'iranestekhdam' | 'eestekhdam' | 'indeed' | 'linkedin';
export type StageId = 'schedule' | 'ip' | SourceId | 'store' | 'rules' | 'llm' | 'inbox';

export interface LogEvent {
  ts: string;
  event: string;
  run_id?: string;
  [field: string]: unknown;
}

export interface RunRow {
  run_id: string;
  started_at: string;
  finished_at: string | null;
  trigger: string;
  status: string;
}

export interface SourceRunRow {
  run_id: string;
  source: string;
  query: string;
  fetched: number;
  new: number;
  status: string;
  error: string | null;
  duration_ms: number | null;
}

export interface SourceSummary {
  source: string;
  status: NodeStatus;
  searches: number;
  fetched: number;
  new: number;
}

export interface RunSummary {
  id: string;
  trigger: string;
  startedAt: string;
  finishedAt: string | null;
  status: RunStatus;
  reason: string;
  durationMs: number | null;
  newJobs: number;
  sources: SourceSummary[];
}

export interface StageSpan {
  stage: string;
  start: string;
  end: string | null;
  ms: number | null;
}

export interface QueryRow {
  query: string;
  status: string;
  fetched: number;
  new: number;
  error: string | null;
  durationMs: number | null;
}

export interface ProviderUsage {
  provider: string;
  model: string;
  calls: number;
  answered: number;
  inputTokens: number;
  outputTokens: number;
  reasoningTokens: number;
  usd: number;
  paid: boolean;
}

export interface JobLite {
  id: string;
  title: string;
  company: string | null;
  source: string;
  score: number;
  stage: string | null;
  url: string;
}

export interface TimelineEvent {
  ts: string;
  label: string;
  tone: 'info' | 'warn' | 'error' | 'ok';
}

export interface StageNode {
  id: StageId;
  title: string;
  /** Target country codes covered by a source node (e.g. "NL · DE"). */
  countries?: string;
  status: NodeStatus;
  statusText: string;
  metric: { value: string; label: string };
  lines: string[];
  detail: StageDetail;
}

export type StageDetail =
  | { kind: 'schedule'; trigger: string; startedAt: string; finishedAt: string | null; durationMs: number | null; spans: StageSpan[]; events: TimelineEvent[]; retries: RunSummary[] }
  | { kind: 'ip'; checks: TimelineEvent[]; skippedSources: string[] }
  | { kind: 'source'; source: SourceId; queries: QueryRow[]; waits: number; deferred: number | null; detailBudget: number | null; forgotten: number; durationMs: number | null; notInRun: boolean; ticks: LinkedInTick[] | null }
  | { kind: 'store'; inserted: number; forgotten: number; purgedRows: number; purgedRoles: number }
  | { kind: 'rules'; analysed: number; byStatus: Record<string, number>; known: boolean }
  | { kind: 'llm'; exact: boolean; calls: number; answered: number; usd: number; providers: ProviderUsage[]; dayCalls: number; dayCap: number; timeLimit: boolean; stopAfterMinutes: number; ipStopped: boolean }
  | { kind: 'inbox'; newInRun: number; newAtMin: number; newAtNotify: number; minScore: number; notifyScore: number; toasts: number; top: JobLite[]; inboxNow: number; applied: number };

export interface StageEdge {
  id: string;
  source: StageId;
  target: StageId;
  volume: number;
  state: 'flow' | 'idle' | 'warn' | 'active' | 'off';
  label: string | null;
}

export interface Pipeline {
  run: RunSummary;
  live: boolean;
  activeStage: StageId | null;
  nodes: StageNode[];
  edges: StageEdge[];
}

export interface CostDay {
  day: string;
  calls: number;
  exact: boolean;
  usd: number;
  /** The part of usd estimated from the call count (calls with no stored tokens). */
  estimatedUsd: number;
  inputTokens: number;
  outputTokens: number;
}

export interface Costs {
  days: CostDay[];
  providers: ProviderUsage[];
  today: { day: string; calls: number; cap: number; usd: number };
  month: { usd: number; estimatedPart: number; projectedUsd: number };
  /**
   * checkedAt / reportedUsd: the OpenAI billing figure the credit starts from, when one is set.
   * perDayUsd: the average of the last 7 full days (paid days only); daysLeft: leftUsd at that pace.
   */
  credit: {
    boughtUsd: number;
    usedUsd: number;
    leftUsd: number;
    since: string;
    checkedAt: string | null;
    reportedUsd: number | null;
    sinceCheckUsd: number;
    perDayUsd: number | null;
    daysLeft: number | null;
  };
  perJobUsd: number | null;
  exactSince: string | null;
  /** Ask JobRadar's model calls (the observer's own), already inside days, month and credit. */
  ask: { calls: number; usd: number; todayUsd: number };
}

/** One LinkedIn tick (a trickle run: LinkedIn alone, one search). */
export interface LinkedInTick {
  id: string;
  startedAt: string;
  status: string;
  blocked: boolean;
  new: number;
  query: string | null;
}

/** LinkedIn's ticks, from JobRadar's linkedin_trickle.json and its runs. */
export interface LinkedInTicks {
  enabled: boolean;
  lastTick: string | null;
  nextTick: string | null;
  pausedUntil: string | null;
  blockedInRow: number;
  reason: string;
  today: { ticks: number; new: number; blocked: number };
  recent: LinkedInTick[];
}

/** The daily run, from JobRadar's schedule_state.json (1.16.0: the panel starts it 15 minutes after
 * the computer starts or wakes, from 09:00, never from 19:00). */
export interface DailySchedule {
  /** When the computer came up (the panel's start, or its wake). */
  cameUp: string | null;
  /** cameUp plus the start-up wait: no automatic run before it. */
  readyAt: string | null;
  state: 'waiting' | 'running' | 'done' | 'day_off' | 'closed' | '';
  startedAt: string | null;
  /** Waiting: when it starts. Day off / closed: the earliest start on the next day. */
  nextStart: string | null;
  startupDelayMinutes: number;
  /** When the panel last wrote the file (every minute while it runs): old means the panel is down. */
  writtenAt: string;
}

export interface Overview {
  now: string;
  /** The next daily run: its start when waiting, else the earliest on the next day. */
  nextRunAt: string;
  daily: DailySchedule | null;
  active: { runId: string; trigger: string; startedAt: string; stage: StageId | null; llmCalls: number } | null;
  /** The newest daily run (LinkedIn ticks and retries are not daily runs). */
  lastRun: RunSummary | null;
  linkedin: LinkedInTicks;
  inbox: { atMin: number; atNotify: number; newToday: number; applied: number; minScore: number; notifyScore: number };
  llmToday: { calls: number; cap: number; usd: number };
  /** JobRadar's panel; a role opens there as `${panelUrl}/?job=<id>`. */
  panelUrl: string;
}

/** Semantic search (observer phase 3): a role found by meaning, with JobRadar's current data. */
export interface SearchHit {
  id: string;
  title: string;
  company: string | null;
  city: string | null;
  source: string;
  url: string;
  score: number | null;
  stage: string | null;
  similarity: number;
  applied: boolean;
  firstSeenAt: string;
}

export interface SearchStatus {
  ready: boolean;
  indexed: number;
  roles: number;
  running: boolean;
  progress: { done: number; total: number } | null;
  lastSync: string | null;
  lastError: string | null;
}

export interface SearchResult {
  query: string;
  similarTo: { id: string; title: string } | null;
  hits: SearchHit[];
  status: SearchStatus;
}

/** Ask JobRadar (observer phase 4): one tool the model used while answering. */
export interface AskStep {
  tool: string;
  label: string;
  /** Roles or rows the tool returned. */
  found: number | null;
  ms: number;
  error: string | null;
}

/** A role the answer cites as [R3]. */
export interface AskRole {
  ref: string;
  id: string;
  title: string;
  company: string | null;
  city: string | null;
  source: string;
  url: string;
  score: number | null;
  stage: string | null;
  applied: boolean;
}

export type AskStatus = 'running' | 'done' | 'failed' | 'refused';

export type AskSource = 'page' | 'telegram';

export interface AskRecord {
  id: string;
  askedAt: string;
  question: string;
  status: AskStatus;
  answer: string | null;
  error: string | null;
  steps: AskStep[];
  roles: AskRole[];
  modelCalls: number;
  usd: number;
  model: string | null;
  finishedAt: string | null;
  /** The question this one follows up (its answers are the model's context). */
  parentId: string | null;
  source: AskSource;
  /** GET /api/ask/:id only: the earlier turns of the conversation, oldest first. */
  history?: { id: string; question: string; answer: string | null; roles: AskRole[] }[];
}

/** Ask from Telegram: on once the owner has put the bot token in its file. */
export interface TelegramStatus {
  enabled: boolean;
  /** The token file exists and holds a token. */
  ready: boolean;
  chatId: string | null;
  lastMessageAt: string | null;
  lastError: string | null;
}

export interface AskOverview {
  enabled: boolean;
  model: string | null;
  /** Shared by questions and apply kits. */
  today: { questions: number; maxQuestions: number; usd: number; maxUsd: number };
  running: string | null;
  recent: AskRecord[];
  telegram: TelegramStatus;
}

/** A role in the digest and the reminders. */
export interface DigestRole {
  id: string;
  title: string;
  company: string | null;
  city: string | null;
  source: string;
  url: string;
  score: number | null;
  stage: string | null;
  firstSeen: string;
  /** Hexjobs' expiration date, when the board gives one. */
  expiresAt: string | null;
}

/** An application to follow up: 7 and again 14 days after applying, or on its next-action date. */
export interface FollowUp {
  id: string;
  title: string;
  company: string | null;
  url: string | null;
  appliedAt: string | null;
  days: number | null;
  /** 7 or 14 (days after applying), or 0 for a next-action date that is due. */
  stage: number;
  nextAction: string | null;
  /** JobRadar's score of the role (null once the role is gone). */
  score: number | null;
}

export interface Reminders {
  now: string;
  minScore: number;
  /** The follow-ups worth doing (score at minScore+, or a next step he set), not marked done, best first. */
  followUps: FollowUp[];
  /** Follow-ups due on lower-score applications: counted, not listed. */
  followUpsMore: number;
  /** Follow-ups due that he marked done on the page. */
  followUpsDone: number;
  /** Good roles not applied to whose board listing ends soon. */
  closingSoon: (DigestRole & { daysLeft: number })[];
}

export interface Digest {
  since: string;
  until: string;
  days: number;
  minScore: number;
  /** New this week, minScore+, not applied to or hidden, best first. */
  best: DigestRole[];
  counts: { new60: number; new75: number; inbox60: number; inbox75: number; appliedThisWeek: number; appliedTotal: number };
  closingSoon: (DigestRole & { daysLeft: number })[];
  followUps: FollowUp[];
  runs: { total: number; ok: number; partial: number; failed: number; skipped: number };
  linkedin: { ticks: number; new: number; blocked: number };
  costs: { weekUsd: number; creditLeftUsd: number; daysLeft: number | null };
}

/** An apply kit: what to send for one role, written from his profile and the post. */
export interface ApplyKitContent {
  cv_version: string;
  cv_reason: string;
  fit_summary: string;
  cv_tweaks: string[];
  gaps: { gap: string; how_to_address: string }[];
  cover_letter: string;
  work_permit_note: string;
  questions_to_ask: string[];
}

export interface ApplyKit {
  jobId: string;
  title: string;
  company: string | null;
  url: string;
  score: number | null;
  createdAt: string;
  model: string;
  usd: number;
  content: ApplyKitContent;
}
