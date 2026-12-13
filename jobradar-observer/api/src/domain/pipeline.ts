import { SOURCE_COUNTRIES, SOURCE_NAMES } from './reason';
import { CORE_SOURCES, SHOWN_SOURCES, describeEvent } from './timeline';
import type {
  JobLite,
  LinkedInTicks,
  LogEvent,
  NodeStatus,
  Pipeline,
  ProviderUsage,
  QueryRow,
  RunSummary,
  SourceId,
  SourceRunRow,
  StageEdge,
  StageId,
  StageNode,
  StageSpan,
} from './types';

export interface PipelineInput {
  run: RunSummary;
  rows: SourceRunRow[];
  events: LogEvent[];
  spans: StageSpan[];
  live: boolean;
  activeStage: StageId | null;
  /** Sources the run set out to collect (its run_start event). */
  planned: string[];
  /** Scored roles by analysis status; null for older runs (the next run re-scores every role). */
  analysis: Record<string, number> | null;
  llm: {
    exact: boolean;
    providers: ProviderUsage[];
    dayCalls: number;
    dayCap: number;
    stopAfterMinutes: number;
  };
  inbox: {
    newJobs: JobLite[];
    minScore: number;
    notifyScore: number;
    inboxNow: number;
    applied: number;
  };
  hexjobsDetailBudget: number;
  /** LinkedIn's own ticks, shown on the LinkedIn node of a run that left LinkedIn to them. */
  linkedinTicks: LinkedInTicks | null;
  retries: RunSummary[];
}

const count = (value: number) => value.toLocaleString('en-US');
const sum = <T>(items: T[], pick: (item: T) => number) => items.reduce((total, item) => total + pick(item), 0);

/** Status of one source from its rows in this run. */
export function sourceStatus(rows: SourceRunRow[]): { status: NodeStatus; text: string } {
  if (rows.length === 0) return { status: 'idle', text: 'not in run' };
  if (rows.every((row) => row.error === 'disabled')) return { status: 'off', text: 'turned off' };
  if (rows.every((row) => row.error === 'trickle')) return { status: 'ok', text: 'own ticks' };
  if (rows.some((row) => row.error === 'ip_check_failed')) return { status: 'off', text: 'IP check' };
  if (rows.some((row) => row.status === 'blocked')) {
    return { status: 'warn', text: rows.some((row) => (row.error ?? '').includes('429')) ? 'rate limited' : 'blocked' };
  }
  if (rows.every((row) => row.status === 'error')) return { status: 'error', text: 'failed' };
  if (rows.some((row) => row.status === 'error')) return { status: 'warn', text: 'some errors' };
  if (rows.some((row) => row.status !== 'ok')) return { status: 'warn', text: 'stopped' };
  return { status: 'ok', text: 'ok' };
}

/** The order a run moves through; scoring and LLM calls go job by job, so they run together. */
const FLOW: StageId[] = ['hexjobs', 'devitjobs', 'arbeitnow', 'jobtech', 'cvee', 'meetfrank', 'relocateme', 'eures', 'iranestekhdam', 'eestekhdam', 'indeed', 'linkedin', 'store', 'rules', 'llm', 'inbox'];

function visibleSources(input: PipelineInput): SourceId[] {
  const present = new Set([...input.planned, ...input.rows.map((row) => row.source)]);
  return SHOWN_SOURCES.filter((source) => CORE_SOURCES.includes(source) || present.has(source));
}

/** A live run shows its current stage as running and the stages after it as waiting. */
function liveStatus(id: StageId, input: PipelineInput, done: NodeStatus): NodeStatus {
  const active = input.activeStage;
  if (!input.live || !active) return done;
  if ((SHOWN_SOURCES as string[]).includes(id) && !input.planned.includes(id)) return done;
  if (id === active || (active === 'llm' && id === 'rules')) return 'running';
  const activeAt = active === 'llm' ? FLOW.indexOf('llm') : FLOW.indexOf(active);
  return FLOW.indexOf(id) > activeAt ? 'waiting' : done;
}

/** HH:MM in this machine's zone (the owner's). */
function clock(iso: string): string {
  return new Date(iso).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
}

function formatMs(ms: number | null): string {
  if (ms === null) return '';
  const minutes = Math.round(ms / 60000);
  return minutes >= 1 ? `${minutes} min` : `${Math.max(1, Math.round(ms / 1000))} s`;
}

export function buildPipeline(input: PipelineInput): Pipeline {
  const { run, rows, events } = input;
  const span = (stage: string) => input.spans.find((item) => item.stage === stage) ?? null;
  const has = (name: string) => events.some((event) => event.event === name);
  const ipFailures = events.filter((event) => event.event === 'ip_check_failed');
  const nodes: StageNode[] = [];

  nodes.push({
    id: 'schedule',
    title: 'Schedule',
    status: input.live ? 'running' : 'ok',
    statusText: input.live ? 'running' : run.trigger,
    metric: { value: run.trigger === 'scheduler' ? 'daily' : run.trigger.replace('_', ' '), label: 'started by' },
    lines: [run.durationMs !== null ? `took ${formatMs(run.durationMs)}` : 'in progress'],
    detail: {
      kind: 'schedule',
      trigger: run.trigger,
      startedAt: run.startedAt,
      finishedAt: run.finishedAt,
      durationMs: run.durationMs,
      spans: input.spans,
      events: events.map(describeEvent).filter((item) => item !== null),
      retries: input.retries,
    },
  });

  const skippedByIp = [...new Set(rows.filter((row) => row.error === 'ip_check_failed').map((row) => SOURCE_NAMES[row.source] ?? row.source))];
  const ipBad = run.status === 'skipped' || ipFailures.length > 0;
  nodes.push({
    id: 'ip',
    title: 'IP check',
    status: run.status === 'skipped' ? 'error' : ipBad ? 'warn' : 'ok',
    statusText: run.status === 'skipped' ? 'not US' : ipBad ? 'lost later' : 'US',
    metric: { value: ipBad ? `${ipFailures.length}` : 'US', label: ipBad ? 'failed checks' : 'country' },
    lines: [ipBad ? 'later steps skipped' : 'checked before each step'],
    detail: { kind: 'ip', checks: ipFailures.map(describeEvent).filter((item) => item !== null), skippedSources: skippedByIp },
  });

  let forgottenTotal = 0;
  const shown = visibleSources(input);
  for (const source of shown) {
    const own = rows.filter((row) => row.source === source);
    const state = sourceStatus(own);
    const done = events.find((event) => event.event === 'source_done' && event.source === source);
    const forgotten = Number(done?.forgotten ?? 0);
    forgottenTotal += forgotten;
    const deferredEvent = source === 'hexjobs' ? events.find((event) => event.event === 'hexjobs_details_deferred') : undefined;
    const fetched = sum(own, (row) => row.fetched);
    const fresh = sum(own, (row) => row.new);
    const okSearches = own.filter((row) => row.status === 'ok').length;
    const real = own.filter((row) => row.query !== '*');
    const ticks = source === 'linkedin' && own.length > 0 && own.every((row) => row.error === 'trickle') ? input.linkedinTicks : null;
    if (ticks) {
      const paused = !!ticks.pausedUntil;
      nodes.push({
        id: source,
        title: SOURCE_NAMES[source],
        countries: SOURCE_COUNTRIES[source],
        status: paused ? 'warn' : ticks.enabled ? 'ok' : 'off',
        statusText: paused ? 'paused' : ticks.enabled ? 'every 90 min' : 'off',
        metric: { value: count(ticks.today.new), label: 'new today' },
        lines: [
          `${ticks.today.ticks} ticks today, ${ticks.today.blocked} blocked`,
          paused ? `paused until ${clock(ticks.pausedUntil!)}` : ticks.nextTick ? `next tick ${clock(ticks.nextTick)}` : '',
        ].filter(Boolean),
        detail: {
          kind: 'source', source, queries: [], waits: 0, deferred: null, detailBudget: null, forgotten: 0,
          durationMs: null, notInRun: false, ticks: ticks.recent,
        },
      });
      continue;
    }
    const status = liveStatus(source, input, state.status);
    nodes.push({
      id: source,
      title: SOURCE_NAMES[source],
      countries: SOURCE_COUNTRIES[source],
      status,
      statusText: status === 'running' ? 'collecting' : status === 'waiting' ? 'waiting' : state.text,
      metric: { value: count(fresh), label: 'new jobs' },
      lines: own.length
        ? [`${count(fetched)} seen, ${okSearches}/${real.length || own.length} searches`, formatMs(span(source)?.ms ?? null)].filter(Boolean)
        : [],
      detail: {
        kind: 'source',
        source,
        queries: own.map<QueryRow>((row) => ({
          query: row.query,
          status: row.status,
          fetched: row.fetched,
          new: row.new,
          error: row.error,
          durationMs: row.duration_ms,
        })),
        waits: events.filter((event) => event.event === 'source_waiting' && event.source === source).length,
        deferred: deferredEvent ? Number(deferredEvent.offers) : null,
        detailBudget: source === 'hexjobs' ? input.hexjobsDetailBudget : null,
        forgotten,
        durationMs: span(source)?.ms ?? null,
        notInRun: own.length === 0 && !input.planned.includes(source),
        ticks: null,
      },
    });
  }

  const purges = events.filter((event) => event.event === 'jobs_purged');
  const purgedRows = sum(purges, (event) => Number(event.deleted_rows ?? 0));
  nodes.push({
    id: 'store',
    title: 'Store and dedupe',
    status: liveStatus('store', input, 'ok'),
    statusText: 'ok',
    metric: { value: count(run.newJobs), label: 'new rows' },
    lines: [`${count(forgottenTotal)} reposts dropped`, `${count(purgedRows)} closed removed`],
    detail: {
      kind: 'store',
      inserted: run.newJobs,
      forgotten: forgottenTotal,
      purgedRows,
      purgedRoles: sum(purges, (event) => Number(event.deleted_roles ?? 0)),
    },
  });

  const byStatus = input.analysis ?? {};
  const analysed = sum(Object.values(byStatus), (value) => value);
  const skippedByRules = byStatus.skipped ?? 0;
  nodes.push({
    id: 'rules',
    title: 'Scoring',
    status: liveStatus('rules', input, analysed ? 'ok' : 'idle'),
    statusText: input.analysis === null ? 'not kept' : analysed ? 'ok' : 'no scoring',
    metric: { value: input.analysis === null ? '—' : count(analysed), label: 'jobs scored' },
    lines:
      input.analysis === null
        ? ['kept for the newest run only']
        : analysed
          ? [`${count(skippedByRules)} skipped by rules`, `${count(analysed - skippedByRules)} sent on`]
          : [],
    detail: { kind: 'rules', analysed, byStatus, known: input.analysis !== null },
  });

  const calls = sum(input.llm.providers, (item) => item.calls);
  const usd = sum(input.llm.providers, (item) => item.usd);
  const timeLimit = has('llm_time_limit');
  const capReached = input.llm.dayCalls >= input.llm.dayCap;
  const ipStopped = ipFailures.some((event) => event.step === 'llm');
  let llmStatus: NodeStatus = 'ok';
  let llmText = 'ok';
  if (ipStopped) [llmStatus, llmText] = ['off', 'IP check'];
  else if (timeLimit) [llmStatus, llmText] = ['warn', 'time limit'];
  else if (capReached) [llmStatus, llmText] = ['warn', 'daily cap'];
  else if (!calls && input.llm.exact) [llmStatus, llmText] = ['idle', 'no calls'];
  const shownCalls = input.llm.exact ? calls : input.llm.dayCalls;
  nodes.push({
    id: 'llm',
    title: 'LLM',
    status: liveStatus('llm', input, llmStatus),
    statusText: input.live && input.activeStage === 'llm' ? 'analysing' : llmText,
    metric: { value: input.llm.exact ? `$${usd.toFixed(3)}` : count(shownCalls), label: input.llm.exact ? `${count(calls)} calls` : 'calls that day' },
    lines: [`${count(input.llm.dayCalls)} / ${count(input.llm.dayCap)} today`, input.llm.exact ? '' : 'cost estimated'].filter(Boolean),
    detail: {
      kind: 'llm',
      exact: input.llm.exact,
      calls: shownCalls,
      answered: sum(input.llm.providers, (item) => item.answered),
      usd,
      providers: input.llm.providers,
      dayCalls: input.llm.dayCalls,
      dayCap: input.llm.dayCap,
      timeLimit,
      stopAfterMinutes: input.llm.stopAfterMinutes,
      ipStopped,
    },
  });

  const { newJobs, minScore, notifyScore } = input.inbox;
  const atMin = newJobs.filter((job) => job.score >= minScore);
  const atNotify = newJobs.filter((job) => job.score >= notifyScore);
  const toasts = sum(events.filter((event) => event.event === 'notify' && event.shown), (event) => Number(event.count ?? 0));
  nodes.push({
    id: 'inbox',
    title: 'Inbox',
    status: liveStatus('inbox', input, 'ok'),
    statusText: 'ok',
    metric: { value: count(atMin.length), label: `new at ${minScore}+` },
    lines: [`${count(atNotify.length)} at ${notifyScore}+, ${count(toasts)} toasts`, `${count(input.inbox.inboxNow)} at ${minScore}+ in total`],
    detail: {
      kind: 'inbox',
      newInRun: newJobs.length,
      newAtMin: atMin.length,
      newAtNotify: atNotify.length,
      minScore,
      notifyScore,
      toasts,
      top: atMin.slice(0, 10),
      inboxNow: input.inbox.inboxNow,
      applied: input.inbox.applied,
    },
  });

  for (const item of nodes) {
    if (item.status === 'waiting') item.statusText = 'waiting';
  }
  return { run, live: input.live, activeStage: input.activeStage, nodes, edges: buildEdges(nodes, input, shown) };
}

function buildEdges(nodes: StageNode[], input: PipelineInput, shown: SourceId[]): StageEdge[] {
  const node = (id: StageId) => nodes.find((item) => item.id === id)!;
  const edges: StageEdge[] = [];
  const state = (target: StageId, volume: number, warn = false): StageEdge['state'] => {
    const status = node(target).status;
    if (status === 'running') return 'active';
    if (status === 'waiting' || status === 'off' || status === 'idle') return 'off';
    if (warn) return 'warn';
    return volume > 0 ? 'flow' : 'idle';
  };
  const add = (source: StageId, target: StageId, volume: number, label: string | null, warn = false) =>
    edges.push({ id: `${source}-${target}`, source, target, volume, state: state(target, volume, warn), label });

  add('schedule', 'ip', 1, null);
  // A run that left LinkedIn to its own ticks (one search every 90 min): LinkedIn is wired like the
  // other sources with today's ticks on its lines, blue while they work, pink while LinkedIn
  // refuses them (asked on 2026-10-18 instead of the loop under the node).
  const ticks = input.linkedinTicks;
  const ipDetail = node('ip').detail as Extract<StageNode['detail'], { kind: 'ip' }>;
  const ipSkipped = new Set(ipDetail.skippedSources);
  const tickInState = (source: SourceId): StageEdge['state'] => {
    const status = node(source).status;
    if (status === 'running') return 'active';
    return ipSkipped.has(source) ? 'warn' : 'flow';
  };
  const tickOutState = (source: StageId): StageEdge['state'] => {
    const status = node(source).status;
    return status === 'running' ? 'active' : status === 'warn' ? 'warn' : 'flow';
  };
  for (const source of shown) {
    const detail = node(source).detail as Extract<StageNode['detail'], { kind: 'source' }>;
    if (detail.ticks && ticks) {
      const label = ticks.pausedUntil ? 'ticks paused' : ticks.today.ticks ? `${count(ticks.today.ticks)} ticks today` : 'a tick every 90 min';
      edges.push({ id: `ip-${source}`, source: 'ip', target: source, volume: ticks.today.ticks, state: tickInState(source), label });
    } else add('ip', source, detail.queries.length, detail.queries.length ? `${detail.queries.length} searches` : null, ipSkipped.has(source));
  }
  for (const source of shown) {
    const detail = node(source).detail as Extract<StageNode['detail'], { kind: 'source' }>;
    if (detail.ticks && ticks) {
      const label = ticks.today.ticks ? `${count(ticks.today.new)} new today` : null;
      edges.push({ id: `${source}-store`, source, target: 'store', volume: ticks.today.new, state: tickOutState(source), label });
      continue;
    }
    const fetched = sum(detail.queries, (row) => row.fetched);
    const fresh = sum(detail.queries, (row) => row.new);
    add(source, 'store', fetched, fetched ? `${count(fresh)} new` : null, node(source).status === 'warn');
  }
  add('store', 'rules', input.run.newJobs, null);
  const llm = node('llm').detail as Extract<StageNode['detail'], { kind: 'llm' }>;
  // Without stored tokens the count is the whole day's, not this run's: no label then.
  const runCalls = llm.exact ? llm.calls : 0;
  add('rules', 'llm', runCalls, runCalls ? `${count(runCalls)} calls` : null);
  const inbox = node('inbox').detail as Extract<StageNode['detail'], { kind: 'inbox' }>;
  add('llm', 'inbox', inbox.newInRun, inbox.newAtMin ? `${count(inbox.newAtMin)} good` : null, node('llm').status === 'warn');
  edges.push({ id: 'inbox-schedule', source: 'inbox', target: 'schedule', volume: 1, state: 'idle', label: 'next run' });
  return edges;
}
