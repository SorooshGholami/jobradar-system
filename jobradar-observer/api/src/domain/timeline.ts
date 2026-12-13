import { SOURCE_NAMES } from './reason';
import type { LogEvent, RunRow, SourceId, StageId, StageSpan, TimelineEvent } from './types';

/** The order JobRadar collects in (pipeline/run.py SOURCE_ORDER). */
export const SOURCE_ORDER = ['hexjobs', 'devitjobs', 'arbeitnow', 'jobtech', 'cvee', 'meetfrank', 'relocateme', 'eures', 'iranestekhdam', 'eestekhdam', 'indeed', 'linkedin'] as const;
export const CORE_SOURCES: SourceId[] = ['hexjobs', 'indeed', 'linkedin'];
export const SHOWN_SOURCES: SourceId[] = ['hexjobs', 'devitjobs', 'arbeitnow', 'jobtech', 'cvee', 'meetfrank', 'relocateme', 'eures', 'iranestekhdam', 'eestekhdam', 'indeed', 'linkedin'];

/** Events logged with no run id (waits, purges, toasts) are matched to a run by time. */
const GRACE_MS = 5_000;

export function msBetween(start: string, end: string): number {
  return Date.parse(end) - Date.parse(start);
}

export function runEvents(all: LogEvent[], run: RunRow, now: string): LogEvent[] {
  const start = Date.parse(run.started_at) - GRACE_MS;
  const end = Date.parse(run.finished_at ?? now) + GRACE_MS;
  return all.filter((event) => {
    if (event.run_id) return event.run_id === run.run_id;
    const at = Date.parse(event.ts);
    return at >= start && at <= end;
  });
}

/** Sources this run set out to collect, from its run_start event (else every shown source). */
export function plannedSources(events: LogEvent[]): string[] {
  const start = events.find((event) => event.event === 'run_start');
  return Array.isArray(start?.sources) ? (start.sources as string[]) : [...SOURCE_ORDER];
}

/** How long each collected source and the scoring step took, from the run's own events. */
export function stageSpans(run: RunRow, events: LogEvent[], now: string): StageSpan[] {
  const spans: StageSpan[] = [];
  let boundary = run.started_at;
  for (const event of events) {
    if (event.event !== 'source_done' || typeof event.source !== 'string') continue;
    spans.push({ stage: event.source, start: boundary, end: event.ts, ms: msBetween(boundary, event.ts) });
    boundary = event.ts;
  }
  const finished = events.find((event) => event.event === 'run_finished');
  const end = finished?.ts ?? run.finished_at;
  if (end) {
    spans.push({ stage: 'analysis', start: boundary, end, ms: msBetween(boundary, end) });
  } else if (run.finished_at === null) {
    spans.push({ stage: 'analysis', start: boundary, end: null, ms: msBetween(boundary, now) });
  }
  return spans;
}

/** The stage a live run is in: the first planned source with no source_done yet, else scoring. */
export function activeStage(events: LogEvent[]): StageId {
  const done = new Set(events.filter((event) => event.event === 'source_done').map((event) => String(event.source)));
  for (const source of plannedSources(events)) {
    if (!done.has(source) && (SHOWN_SOURCES as string[]).includes(source)) return source as StageId;
  }
  return 'llm';
}

/** A readable line for each event worth showing on the run's timeline. */
export function describeEvent(event: LogEvent): TimelineEvent | null {
  const name = (value: unknown) => SOURCE_NAMES[String(value)] ?? String(value);
  switch (event.event) {
    case 'run_start':
      return { ts: event.ts, label: `Run started by ${event.trigger}`, tone: 'info' };
    case 'source_done': {
      if (event.status === 'skipped' && event.source === 'pracuj') return null;
      const tone = event.status === 'ok' ? 'ok' : event.status === 'skipped' ? 'warn' : 'warn';
      return { ts: event.ts, label: `${name(event.source)} done: ${event.status}, ${event.fetched ?? 0} seen, ${event.new ?? 0} new`, tone };
    }
    case 'source_waiting':
      return { ts: event.ts, label: `${name(event.source)} waits ${Math.round(Number(event.seconds) / 60)} min after a 429`, tone: 'warn' };
    case 'source_reconnect':
      return { ts: event.ts, label: `${name(event.source)} lost the connection and reconnected`, tone: 'warn' };
    case 'source_session_lost':
      return { ts: event.ts, label: `${name(event.source)} lost the connection for good`, tone: 'error' };
    case 'hexjobs_details_deferred':
      return { ts: event.ts, label: `Hexjobs: ${event.offers} offers wait for their detail page`, tone: 'info' };
    case 'ip_check_failed':
      return { ts: event.ts, label: `IP check failed before ${name(event.step)} (country ${event.country ?? 'unknown'})`, tone: 'error' };
    case 'jobs_purged':
      return { ts: event.ts, label: `Retention removed ${event.deleted_rows} rows (${event.deleted_roles} roles)`, tone: 'info' };
    case 'llm_time_limit':
      return { ts: event.ts, label: `LLM stopped at the ${event.minutes}-minute limit`, tone: 'warn' };
    case 'llm_provider_stopped':
      return { ts: event.ts, label: `LLM provider ${event.provider} stopped: ${event.reason}`, tone: 'warn' };
    case 'llm_failed':
      return { ts: event.ts, label: 'An LLM call failed on every provider', tone: 'warn' };
    case 'run_finished':
      return { ts: event.ts, label: `Run finished: ${event.status}, ${event.new} new`, tone: event.status === 'ok' ? 'ok' : 'warn' };
    case 'notify':
      return event.shown ? { ts: event.ts, label: `Toast shown for ${event.count} new jobs`, tone: 'ok' } : null;
    case 'run_failed':
      return { ts: event.ts, label: 'Run failed', tone: 'error' };
    default:
      return null;
  }
}
