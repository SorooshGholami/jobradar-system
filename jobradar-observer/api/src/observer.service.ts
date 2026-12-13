import { readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';

import { Inject, Injectable, NotFoundException, OnModuleDestroy, Optional } from '@nestjs/common';

import { QUESTION_STORE, type QuestionStore } from './ask/question-store';
import { buildCosts, providerUsage, type CallGroup, type Checkpoint } from './domain/costs';
import { callCost } from './domain/prices';
import { buildPipeline, sourceStatus } from './domain/pipeline';
import { runReason } from './domain/reason';
import { SHOWN_SOURCES, activeStage, msBetween, plannedSources, runEvents, stageSpans } from './domain/timeline';
import type { Costs, DailySchedule, JobLite, LinkedInTick, LinkedInTicks, Overview, Pipeline, RunRow, RunStatus, RunSummary, SourceRunRow } from './domain/types';
import { SETTINGS, type Settings } from './settings';
import { ConfigFile } from './sources/jobradar-config';
import { EventLog } from './sources/event-log';
import { ObserverConfigFile } from './sources/observer-config';
import { ReadonlyDb } from './sources/readonly-db';
import { runIsAlive } from './sources/run-lock';

export const CLOCK = Symbol('CLOCK');
export type Clock = () => Date;

/** Tracker statuses that take a job out of the Inbox (jobradar_panel.store.PIPELINE). */
const TRACKED = ['applied', 'interview', 'offer', 'rejected'];
const CANONICAL = '(j.canonical_id IS NULL OR j.canonical_id = j.id)';

/** Reads JobRadar's database, run log and config. It never writes anything. */
@Injectable()
export class ObserverService implements OnModuleDestroy {
  private readonly jobs: ReadonlyDb;
  private readonly tracker: ReadonlyDb;
  private readonly log: EventLog;
  private readonly config: ConfigFile;
  private readonly observerConfig: ObserverConfigFile;
  private readonly lockPath: string;

  constructor(
    @Inject(SETTINGS) private readonly settings: Settings,
    @Inject(CLOCK) private readonly clock: Clock,
    /** Ask JobRadar's own calls (phase 4), added to the costs. Absent in older tests. */
    @Optional() @Inject(QUESTION_STORE) private readonly questions?: QuestionStore,
  ) {
    this.jobs = new ReadonlyDb(join(settings.dataDir, 'jobradar.db'));
    this.tracker = new ReadonlyDb(join(settings.dataDir, 'tracker.db'));
    this.log = new EventLog(join(settings.dataDir, 'scheduler.log'));
    this.config = new ConfigFile(settings.configPath);
    this.observerConfig = new ObserverConfigFile(settings.observerConfigPath);
    this.lockPath = join(settings.dataDir, 'run.lock');
  }

  onModuleDestroy(): void {
    this.jobs.close();
    this.tracker.close();
  }

  private now(): string {
    return this.clock().toISOString().replace(/\.\d{3}Z$/, '+00:00');
  }

  /** YYYY-MM-DD in JobRadar's run.timezone, the day its LLM counter uses. */
  private llmDay(at: Date): string {
    return new Intl.DateTimeFormat('en-CA', { timeZone: this.config.get().timezone, year: 'numeric', month: '2-digit', day: '2-digit' }).format(at);
  }

  private activeRunId(): string | null {
    const open = this.jobs.get<{ run_id: string }>('SELECT run_id FROM runs WHERE finished_at IS NULL ORDER BY started_at DESC LIMIT 1');
    return open && runIsAlive(this.lockPath) ? open.run_id : null;
  }

  private summarize(run: RunRow, rows: SourceRunRow[], activeId: string | null): RunSummary {
    let status = run.status as RunStatus;
    if (run.finished_at === null) status = run.run_id === activeId ? 'running' : 'interrupted';
    return {
      id: run.run_id,
      trigger: run.trigger,
      startedAt: run.started_at,
      finishedAt: run.finished_at,
      status,
      reason: status === 'interrupted' ? 'Stopped without finishing (killed or the computer slept)' : runReason(run.status, rows),
      durationMs: run.finished_at ? msBetween(run.started_at, run.finished_at) : null,
      newJobs: rows.reduce((total, row) => total + row.new, 0),
      sources: SHOWN_SOURCES.map((source) => {
        const own = rows.filter((row) => row.source === source);
        return {
          source,
          status: sourceStatus(own).status,
          searches: own.length,
          fetched: own.reduce((total, row) => total + row.fetched, 0),
          new: own.reduce((total, row) => total + row.new, 0),
        };
      }),
    };
  }

  private sourceRows(runIds: string[]): SourceRunRow[] {
    if (runIds.length === 0) return [];
    const marks = runIds.map(() => '?').join(', ');
    return this.jobs.all<SourceRunRow>(
      `SELECT run_id, source, query, fetched, new, status, error, duration_ms FROM source_runs WHERE run_id IN (${marks}) ORDER BY rowid`,
      ...runIds,
    );
  }

  /** kind "main": daily, catch-up, Run now and retries; "ticks": LinkedIn ticks; "all": both. */
  runs(limit = 30, kind: 'main' | 'ticks' | 'all' = 'main'): RunSummary[] {
    const where = kind === 'main' ? "WHERE trigger != 'trickle'" : kind === 'ticks' ? "WHERE trigger = 'trickle'" : '';
    const runs = this.jobs.all<RunRow>(`SELECT run_id, started_at, finished_at, trigger, status FROM runs ${where} ORDER BY started_at DESC LIMIT ?`, limit);
    const rows = this.sourceRows(runs.map((run) => run.run_id));
    const activeId = this.activeRunId();
    return runs.map((run) => this.summarize(run, rows.filter((row) => row.run_id === run.run_id), activeId));
  }

  pipeline(id: string): Pipeline {
    const run =
      id === 'latest'
        ? this.jobs.get<RunRow>("SELECT run_id, started_at, finished_at, trigger, status FROM runs WHERE trigger != 'trickle' ORDER BY started_at DESC LIMIT 1")
        : this.jobs.get<RunRow>('SELECT run_id, started_at, finished_at, trigger, status FROM runs WHERE run_id = ?', id);
    if (!run) throw new NotFoundException(`No run ${id}`);
    const config = this.config.get();
    const now = this.now();
    const activeId = this.activeRunId();
    const live = run.run_id === activeId;
    const rows = this.sourceRows([run.run_id]);
    const events = runEvents(this.log.events(), run, now);
    const until = run.finished_at ?? now;
    const newest = this.jobs.get<{ run_id: string }>('SELECT run_id FROM runs ORDER BY started_at DESC LIMIT 1');

    // Every run re-scores every role, so analysed_at only tells about the newest run.
    let analysis: Record<string, number> | null = null;
    if (newest?.run_id === run.run_id) {
      analysis = {};
      for (const row of this.jobs.all<{ status: string; n: number }>(
        'SELECT status, count(*) AS n FROM analysis WHERE analysed_at >= ? AND analysed_at <= ? GROUP BY status',
        run.started_at,
        until,
      )) {
        analysis[row.status] = row.n;
      }
    }

    const day = this.llmDay(new Date(run.started_at));
    let groups: CallGroup[] = [];
    let exact = false;
    if (this.jobs.hasTable('llm_calls')) {
      groups = this.callGroups('ts >= ? AND ts <= ?', run.started_at, until);
      const first = this.jobs.get<{ ts: string | null }>('SELECT min(ts) AS ts FROM llm_calls');
      exact = groups.length > 0 || (!!first?.ts && run.started_at >= first.ts);
    }
    const dayCalls = this.jobs.get<{ calls: number }>('SELECT calls FROM llm_usage WHERE day = ?', day)?.calls ?? 0;

    const fresh = this.jobs.all<JobLite & { first_seen_at: string }>(
      `SELECT j.id, j.title, j.company, j.source, j.url, a.score, a.stage, j.first_seen_at
       FROM jobs j JOIN analysis a ON a.job_id = j.id
       WHERE ${CANONICAL} AND j.first_seen_at >= ? AND j.first_seen_at <= ?
       ORDER BY a.score DESC`,
      run.started_at,
      until,
    );
    const tracked = this.trackedIds();
    const hidden = this.hiddenIds();
    const excluded = new Set([...tracked, ...hidden]);
    const retries =
      run.trigger === 'retry'
        ? []
        : this.jobs.all<RunRow>(
            `SELECT run_id, started_at, finished_at, trigger, status FROM runs
             WHERE trigger = 'retry' AND started_at > ?
               AND started_at < coalesce((SELECT min(started_at) FROM runs WHERE trigger != 'retry' AND started_at > ?), '9999')
             ORDER BY started_at`,
            run.started_at,
            run.started_at,
          );
    const retryRows = this.sourceRows(retries.map((item) => item.run_id));

    return buildPipeline({
      run: this.summarize(run, rows, activeId),
      rows,
      events,
      spans: stageSpans(run, events, now),
      live,
      activeStage: live ? activeStage(events) : null,
      planned: plannedSources(events),
      analysis,
      llm: { exact, providers: providerUsage(groups), dayCalls, dayCap: config.llmCallsPerDay, stopAfterMinutes: config.llmStopAfterMinutes },
      inbox: {
        newJobs: fresh.filter((job) => !hidden.has(job.id)).map(({ first_seen_at: _seen, ...job }) => job),
        minScore: config.minScore,
        notifyScore: config.notifyScore,
        inboxNow: this.inboxCount(config.minScore, excluded),
        applied: tracked.size,
      },
      hexjobsDetailBudget: config.hexjobsDetailsPerRun,
      linkedinTicks: this.linkedinTicks(),
      retries: retries.map((item) => this.summarize(item, retryRows.filter((row) => row.run_id === item.run_id), activeId)),
    });
  }

  private callGroups(where: string, ...params: string[]): CallGroup[] {
    return this.jobs.all<CallGroup>(
      `SELECT day, provider, model, count(*) AS calls, coalesce(sum(answered), 0) AS answered,
              coalesce(sum(input_tokens), 0) AS inputTokens, coalesce(sum(output_tokens), 0) AS outputTokens,
              coalesce(sum(reasoning_tokens), 0) AS reasoningTokens
       FROM llm_calls WHERE ${where} GROUP BY day, provider, model`,
      ...params,
    );
  }

  private trackedIds(): Set<string> {
    try {
      const marks = TRACKED.map(() => '?').join(', ');
      return new Set(
        this.tracker.all<{ job_id: string }>(`SELECT job_id FROM applications WHERE status IN (${marks})`, ...TRACKED).map((row) => row.job_id),
      );
    } catch {
      return new Set(); // no tracker yet
    }
  }

  private hiddenIds(): Set<string> {
    try {
      return new Set(
        this.tracker.all<{ job_id: string }>("SELECT job_id FROM applications WHERE status = 'hidden'").map((row) => row.job_id),
      );
    } catch {
      return new Set();
    }
  }

  private inboxCount(minScore: number, tracked: Set<string>, since?: string): number {
    const rows = this.jobs.all<{ id: string }>(
      `SELECT j.id FROM jobs j JOIN analysis a ON a.job_id = j.id WHERE ${CANONICAL} AND a.score >= ?` + (since ? ' AND j.first_seen_at >= ?' : ''),
      ...(since ? [minScore, since] : [minScore]),
    );
    return rows.filter((row) => !tracked.has(row.id)).length;
  }

  costs(days = 30): Costs {
    const config = this.config.get();
    const usage = this.jobs.all<{ day: string; calls: number }>('SELECT day, calls FROM llm_usage ORDER BY day');
    const hasCalls = this.jobs.hasTable('llm_calls');
    const groups = hasCalls ? this.callGroups('1 = 1') : [];
    const askGroups = this.questions?.callGroups() ?? [];
    const credit = this.observerConfig.get().credit;
    let checkpoint: Checkpoint | null = null;
    if (credit) {
      const day = this.llmDay(new Date(credit.checkedAt));
      const after = [
        ...(hasCalls ? this.callGroups('day = ? AND ts > ?', day, credit.checkedAt) : []),
        ...(this.questions?.callGroups('day = ? AND ts > ?', day, credit.checkedAt) ?? []),
      ];
      const sameDayAfterUsd = after.reduce((total, group) => total + callCost(group.model, group.inputTokens, group.outputTokens), 0);
      checkpoint = { ...credit, day, sameDayAfterUsd };
    }
    return buildCosts({ usage, groups, askGroups, today: this.llmDay(this.clock()), cap: config.llmCallsPerDay, days, checkpoint });
  }

  /** LinkedIn's ticks: the panel's linkedin_trickle.json (next tick, pause) and the tick runs.
   * A tick's search is its one query row; JobRadar 1.15.0 may add a '(job page retry)' row, left out. */
  linkedinTicks(): LinkedInTicks {
    let state: Record<string, unknown> = {};
    try {
      state = JSON.parse(readFileSync(join(this.settings.dataDir, 'linkedin_trickle.json'), 'utf8')) as Record<string, unknown>;
    } catch {
      // written by the panel's watch every minute; missing before the first one
    }
    const recent = this.jobs.all<{ run_id: string; started_at: string; status: string; blocked: number; fresh: number; query: string | null }>(
      `SELECT r.run_id, r.started_at, r.status, coalesce(max(s.status = 'blocked'), 0) AS blocked,
              coalesce(sum(s.new), 0) AS fresh, max(CASE WHEN s.query != '(job page retry)' THEN s.query END) AS query
       FROM runs r LEFT JOIN source_runs s ON s.run_id = r.run_id AND s.source = 'linkedin'
       WHERE r.trigger = 'trickle' GROUP BY r.run_id ORDER BY r.started_at DESC LIMIT 20`,
    );
    const ticks: LinkedInTick[] = recent.map((row) => ({
      id: row.run_id, startedAt: row.started_at, status: row.status, blocked: !!row.blocked, new: row.fresh, query: row.query,
    }));
    const midnight = new Date(this.clock());
    midnight.setHours(0, 0, 0, 0);
    const today = ticks.filter((tick) => Date.parse(tick.startedAt) >= midnight.getTime());
    const text = (value: unknown) => (typeof value === 'string' ? value : null);
    return {
      enabled: state.enabled === true,
      lastTick: text(state.last_tick),
      nextTick: text(state.next_tick),
      pausedUntil: text(state.paused_until),
      blockedInRow: typeof state.blocked_in_row === 'number' ? state.blocked_in_row : 0,
      reason: text(state.reason) ?? '',
      today: { ticks: today.length, new: today.reduce((sum, tick) => sum + tick.new, 0), blocked: today.filter((tick) => tick.blocked).length },
      recent: ticks,
    };
  }

  /** The daily run: the panel's schedule_state.json (JobRadar 1.16.0, rewritten every minute).
   * Null before the first one or with an older JobRadar. */
  dailySchedule(): DailySchedule | null {
    const file = join(this.settings.dataDir, 'schedule_state.json');
    let state: Record<string, unknown>;
    let writtenAt: string;
    try {
      state = JSON.parse(readFileSync(file, 'utf8')) as Record<string, unknown>;
      writtenAt = statSync(file).mtime.toISOString();
    } catch {
      return null;
    }
    const daily = (state.daily ?? {}) as Record<string, unknown>;
    const text = (value: unknown) => (typeof value === 'string' ? value : null);
    return {
      cameUp: text(state.came_up),
      readyAt: text(state.ready_at),
      state: (text(daily.state) ?? '') as DailySchedule['state'],
      startedAt: text(daily.started_at),
      nextStart: text(daily.next_start),
      startupDelayMinutes: typeof state.startup_delay_minutes === 'number' ? state.startup_delay_minutes : 15,
      writtenAt,
    };
  }

  /** Every LinkedIn tick since `since` (ISO), newest first: the weekly digest counts them. */
  ticksSince(since: string): LinkedInTick[] {
    return this.jobs
      .all<{ run_id: string; started_at: string; status: string; blocked: number; fresh: number; query: string | null }>(
        `SELECT r.run_id, r.started_at, r.status, coalesce(max(s.status = 'blocked'), 0) AS blocked,
                coalesce(sum(s.new), 0) AS fresh, max(CASE WHEN s.query != '(job page retry)' THEN s.query END) AS query
         FROM runs r LEFT JOIN source_runs s ON s.run_id = r.run_id AND s.source = 'linkedin'
         WHERE r.trigger = 'trickle' AND r.started_at >= ? GROUP BY r.run_id ORDER BY r.started_at DESC`,
        since,
      )
      .map((row) => ({ id: row.run_id, startedAt: row.started_at, status: row.status, blocked: !!row.blocked, new: row.fresh, query: row.query }));
  }

  /** The run in progress, if any: cheap enough to poll every 2 seconds. */
  live(): Overview['active'] {
    const id = this.activeRunId();
    if (!id) return null;
    const run = this.jobs.get<RunRow>('SELECT run_id, started_at, finished_at, trigger, status FROM runs WHERE run_id = ?', id);
    if (!run) return null;
    const events = runEvents(this.log.events(), run, this.now());
    const llmCalls = this.jobs.hasTable('llm_calls')
      ? (this.jobs.get<{ n: number }>('SELECT count(*) AS n FROM llm_calls WHERE ts >= ?', run.started_at)?.n ?? 0)
      : 0;
    return { runId: run.run_id, trigger: run.trigger, startedAt: run.started_at, stage: activeStage(events), llmCalls };
  }

  overview(): Overview {
    const config = this.config.get();
    const now = this.clock();
    const midnight = new Date(now);
    midnight.setHours(0, 0, 0, 0);
    const tracked = this.trackedIds();
    const excluded = new Set([...tracked, ...this.hiddenIds()]);
    const costs = this.costs(1);
    const daily = this.dailySchedule();
    return {
      now: this.now(),
      nextRunAt: daily?.nextStart ?? nextDaily(now, this.settings.dailyAt, config.daysOff).toISOString(),
      daily,
      active: this.live(),
      lastRun: this.runs(1, 'main')[0] ?? null,
      linkedin: this.linkedinTicks(),
      inbox: {
        atMin: this.inboxCount(config.minScore, excluded),
        atNotify: this.inboxCount(config.notifyScore, excluded),
        newToday: this.inboxCount(config.minScore, excluded, midnight.toISOString().replace(/\.\d{3}Z$/, '+00:00')),
        applied: tracked.size,
        minScore: config.minScore,
        notifyScore: config.notifyScore,
      },
      llmToday: { calls: costs.today.calls, cap: costs.today.cap, usd: costs.today.usd },
      panelUrl: config.panelUrl,
    };
  }
}

const WEEKDAYS = ['sunday', 'monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday'];

/** The earliest next daily run, in this machine's local time, past days off: the fallback when the
 * panel has not written schedule_state.json (JobRadar before 1.16.0). */
export function nextDaily(now: Date, at: string, daysOff: string[] = []): Date {
  const [hours, minutes] = at.split(':').map(Number);
  const next = new Date(now);
  next.setHours(hours, minutes, 0, 0);
  if (next <= now) next.setDate(next.getDate() + 1);
  for (let guard = 0; guard < 7 && daysOff.includes(WEEKDAYS[next.getDay()]); guard += 1) next.setDate(next.getDate() + 1);
  return next;
}
