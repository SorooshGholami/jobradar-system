import type { Costs, Digest, DigestRole, FollowUp, LinkedInTick, Reminders, RunSummary } from '../domain/types';
import { TRACKED, type Role } from '../ask/jobradar-data';

/** One tracker row with its role (null once JobRadar deleted the role). */
export interface Application {
  jobId: string;
  status: string;
  appliedAt: string | null;
  nextAction: string | null;
  nextActionDate: string | null;
  role: Role | null;
}

const DAY = 86_400_000;
/** Follow-up reminders, in days after applying. */
export const FOLLOW_UP_DAYS = [7, 14];

export function toDigestRole(role: Role): DigestRole {
  return {
    id: role.id,
    title: role.title,
    company: role.company,
    city: role.city,
    source: role.source,
    url: role.url,
    score: role.score,
    stage: role.stage,
    firstSeen: role.firstSeen,
    expiresAt: role.expiresAt,
  };
}

const open = (role: Role) => !role.tracker || !(TRACKED.includes(role.tracker) || role.tracker === 'hidden');

/** Whole days from now until the board's expiration date (its own day counts as 0). */
export function daysUntil(expiresAt: string, now: Date): number | null {
  // A bare date ("2026-10-18") means the listing runs through that day.
  const end = Date.parse(/^\d{4}-\d{2}-\d{2}$/.test(expiresAt) ? `${expiresAt}T23:59:59Z` : expiresAt);
  if (Number.isNaN(end)) return null;
  return Math.floor((end - now.getTime()) / DAY);
}

/** Days since an ISO date or a bare YYYY-MM-DD (taken as noon UTC). */
function daysSince(at: string, now: Date): number | null {
  const time = Date.parse(/^\d{4}-\d{2}-\d{2}$/.test(at) ? `${at}T12:00:00Z` : at);
  return Number.isNaN(time) ? null : Math.floor((now.getTime() - time) / DAY);
}

/** Roles at minScore+ he has not applied to or hidden whose listing ends within `withinDays`. */
export function closingSoon(roles: Role[], now: Date, minScore: number, withinDays: number): (DigestRole & { daysLeft: number })[] {
  return roles
    .filter((role) => open(role) && (role.score ?? 0) >= minScore && role.expiresAt)
    .map((role) => ({ ...toDigestRole(role), daysLeft: daysUntil(role.expiresAt!, now) }))
    .filter((role): role is DigestRole & { daysLeft: number } => role.daysLeft !== null && role.daysLeft >= 0 && role.daysLeft <= withinDays)
    .sort((a, b) => a.daysLeft - b.daysLeft || (b.score ?? 0) - (a.score ?? 0));
}

/** The key of one follow-up in the done list: a role's 7-day and 14-day follow-ups are two. */
export const followUpKey = (item: { id: string; stage: number }) => `${item.id}:${item.stage}`;

/**
 * Worth a follow-up: a role at minScore+ or a next step he set himself. On 2026-11-02 he had 369
 * applications, 318 follow-ups due at once (263 sent on 10-21/22), of which 56 at 75+.
 */
export const worthFollowUp = (item: FollowUp, minScore: number) => item.stage === 0 || (item.score ?? 0) >= minScore;

/**
 * Applications to follow up: still "applied" (no interview, offer or rejection yet) 7 or 14 days
 * after applying, plus any next-action date that is due. `stage` lets the sender remind once each.
 */
export function followUps(applications: Application[], now: Date): FollowUp[] {
  const out: FollowUp[] = [];
  const today = now.toISOString().slice(0, 10);
  for (const item of applications) {
    const base = {
      id: item.jobId,
      title: item.role?.title ?? 'A role no longer in JobRadar',
      company: item.role?.company ?? null,
      url: item.role?.url ?? null,
      appliedAt: item.appliedAt,
      nextAction: item.nextAction,
      score: item.role?.score ?? null,
    };
    if (item.nextActionDate && item.nextActionDate.slice(0, 10) <= today && item.status !== 'rejected' && item.status !== 'hidden') {
      out.push({ ...base, days: item.appliedAt ? daysSince(item.appliedAt, now) : null, stage: 0 });
      continue;
    }
    if (item.status !== 'applied' || !item.appliedAt) continue;
    const days = daysSince(item.appliedAt, now);
    if (days === null) continue;
    const stage = [...FOLLOW_UP_DAYS].reverse().find((limit) => days >= limit);
    if (stage) out.push({ ...base, days, stage });
  }
  return out.sort((a, b) => (b.days ?? 0) - (a.days ?? 0));
}

/** The follow-ups to show: worth doing and not marked done, best score first, then the oldest. */
export function followUpsToDo(applications: Application[], now: Date, minScore: number, done: ReadonlySet<string> = new Set()) {
  const due = followUps(applications, now);
  const open = due.filter((item) => !done.has(followUpKey(item)));
  const worth = open
    .filter((item) => worthFollowUp(item, minScore))
    .sort((a, b) => (b.score ?? 0) - (a.score ?? 0) || (b.days ?? 0) - (a.days ?? 0));
  return { worth, more: open.length - worth.length, done: due.length - open.length };
}

export function buildReminders(input: {
  roles: Role[];
  applications: Application[];
  now: Date;
  minScore: number;
  closingDays?: number;
  done?: ReadonlySet<string>;
}): Reminders {
  const todo = followUpsToDo(input.applications, input.now, input.minScore, input.done);
  return {
    now: input.now.toISOString(),
    minScore: input.minScore,
    followUps: todo.worth,
    followUpsMore: todo.more,
    followUpsDone: todo.done,
    closingSoon: closingSoon(input.roles, input.now, input.minScore, input.closingDays ?? 2),
  };
}

/** The week in one message: best new roles, what to follow up, what closes, runs, LinkedIn, money. */
export function buildDigest(input: {
  roles: Role[];
  applications: Application[];
  runs: RunSummary[];
  ticks: LinkedInTick[];
  costs: Costs;
  now: Date;
  days: number;
  minScore: number;
  done?: ReadonlySet<string>;
}): Digest {
  const { roles, now, days, minScore } = input;
  const since = new Date(now.getTime() - days * DAY);
  const fresh = roles.filter((role) => Date.parse(role.firstSeen) >= since.getTime());
  const openRoles = roles.filter(open);
  const best = fresh
    .filter((role) => open(role) && (role.score ?? 0) >= minScore)
    .sort((a, b) => (b.score ?? 0) - (a.score ?? 0) || b.firstSeen.localeCompare(a.firstSeen))
    .slice(0, 10)
    .map(toDigestRole);
  const applied = input.applications.filter((item) => TRACKED.includes(item.status));
  const appliedThisWeek = applied.filter((item) => {
    const ago = item.appliedAt ? daysSince(item.appliedAt, now) : null;
    return ago !== null && ago < days;
  }).length;
  const inWeek = <T extends { startedAt: string }>(items: T[]) => items.filter((item) => Date.parse(item.startedAt) >= since.getTime());
  const weekRuns = inWeek(input.runs);
  const weekTicks = inWeek(input.ticks);
  const weekStart = since.toISOString().slice(0, 10);
  return {
    since: since.toISOString(),
    until: now.toISOString(),
    days,
    minScore,
    best,
    counts: {
      new60: fresh.filter((role) => (role.score ?? 0) >= 60).length,
      new75: fresh.filter((role) => (role.score ?? 0) >= 75).length,
      inbox60: openRoles.filter((role) => (role.score ?? 0) >= 60).length,
      inbox75: openRoles.filter((role) => (role.score ?? 0) >= 75).length,
      appliedThisWeek,
      appliedTotal: applied.length,
    },
    closingSoon: closingSoon(roles, now, minScore, 7),
    followUps: followUpsToDo(input.applications, now, minScore, input.done).worth,
    runs: {
      total: weekRuns.length,
      ok: weekRuns.filter((run) => run.status === 'ok').length,
      partial: weekRuns.filter((run) => run.status === 'partial').length,
      failed: weekRuns.filter((run) => run.status === 'failed' || run.status === 'interrupted').length,
      skipped: weekRuns.filter((run) => run.status === 'skipped').length,
    },
    linkedin: {
      ticks: weekTicks.length,
      new: weekTicks.reduce((total, tick) => total + tick.new, 0),
      blocked: weekTicks.filter((tick) => tick.blocked).length,
    },
    costs: {
      weekUsd: input.costs.days.filter((day) => day.day >= weekStart).reduce((total, day) => total + day.usd, 0),
      creditLeftUsd: input.costs.credit.leftUsd,
      daysLeft: input.costs.credit.daysLeft,
    },
  };
}
