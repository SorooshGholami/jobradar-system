import { tool, type StructuredToolInterface } from '@langchain/core/tools';
import * as z from 'zod';

import type { AskRole, AskStep, Costs, LinkedInTicks, RunSummary } from '../domain/types';
import { TRACKED, cityMatches, fold, type JobradarData, type Role } from './jobradar-data';

/** Short names for the roles one question's tools returned, so the answer can cite [R3]. */
export class RefBook {
  private readonly refs = new Map<string, string>();
  private readonly roles = new Map<string, Role>();
  private last = 0;

  ref(role: Role): string {
    let ref = this.refs.get(role.id);
    if (!ref) {
      this.last += 1;
      ref = `R${this.last}`;
      this.refs.set(role.id, ref);
    }
    this.roles.set(ref, role);
    return ref;
  }

  /** A ref an earlier turn gave a role: it keeps it, and new roles are numbered after it. */
  seed(ref: string, role: Role): void {
    const number = Number(/^R(\d+)$/.exec(ref)?.[1]);
    if (!number || this.roles.has(ref) || this.refs.has(role.id)) return;
    this.refs.set(role.id, ref);
    this.roles.set(ref, role);
    this.last = Math.max(this.last, number);
  }

  /** "R3", "[R3]" or a job id. */
  resolve(text: string): Role | undefined {
    const ref = /R\d+/i.exec(text)?.[0]?.toUpperCase();
    if (ref && this.roles.has(ref)) return this.roles.get(ref);
    const ref2 = this.refs.get(text.trim());
    return ref2 ? this.roles.get(ref2) : undefined;
  }

  /**
   * The model sometimes writes a known ref bare or in bold ("R1", "**R1**") instead of "[R1]":
   * those become "[R1]", so the page and Telegram treat every citation alike. Unknown refs stay.
   */
  normalize(answer: string): string {
    return answer
      .replace(/\*\*\[?(R\d+)\]?\*\*/g, (whole, ref: string) => (this.roles.has(ref) ? `[${ref}]` : whole))
      .replace(/(?<![[\w])(R\d+)(?![\]\w])/g, (whole, ref: string) => (this.roles.has(ref) ? `[${ref}]` : whole));
  }

  /** The roles an answer cites, in the order it first names them. */
  cited(answer: string): AskRole[] {
    const out: AskRole[] = [];
    const seen = new Set<string>();
    for (const match of answer.matchAll(/\[(R\d+)\]/g)) {
      const ref = match[1];
      const role = this.roles.get(ref);
      if (!role || seen.has(ref)) continue;
      seen.add(ref);
      out.push({
        ref,
        id: role.id,
        title: role.title,
        company: role.company,
        city: role.city,
        source: role.source,
        url: role.url,
        score: role.score,
        stage: role.stage,
        applied: !!role.tracker && TRACKED.includes(role.tracker),
      });
    }
    return out;
  }
}

/** A role as the model sees it: unknown fields left out to keep the tokens down. */
export function brief(role: Role, refs: RefBook, extra: Record<string, unknown> = {}): Record<string, unknown> {
  const out: Record<string, unknown> = {
    ref: refs.ref(role),
    title: role.title,
    company: role.company,
    city: role.city,
    ...(role.country ? { country: role.country } : {}),
    score: role.score,
    stage: role.stage,
    family: role.family,
    source: role.source,
    seen: role.firstSeen.slice(0, 10),
    ...extra,
  };
  if (role.workMode) out.work_mode = role.workMode;
  if (role.contract) out.contract = role.contract;
  if (role.polish) out.polish = role.polish;
  if (role.seniority) out.seniority = role.seniority;
  if (role.yearsRequired !== null) out.years_required = role.yearsRequired;
  if (role.salary) out.salary = role.salary;
  if (role.foreignersSignal) out.welcomes_foreigners = true;
  if (role.analysis === 'skipped') out.skipped_by_rules = true;
  if (role.tracker) out.tracker = role.tracker;
  return out;
}

const COUNTRY_ALIASES: Record<string, string> = {
  pl: 'PL', poland: 'PL', polska: 'PL',
  nl: 'NL', netherlands: 'NL', holland: 'NL', nederland: 'NL',
  de: 'DE', germany: 'DE', deutschland: 'DE',
  ee: 'EE', estonia: 'EE', eesti: 'EE',
  se: 'SE', sweden: 'SE', sverige: 'SE',
  ir: 'IR', iran: 'IR',
};

function normalizeCountry(value: string): string {
  const key = fold(value.trim());
  return COUNTRY_ALIASES[key] ?? value.trim().toUpperCase();
}

export const FILTERS = z.object({
  min_score: z.number().int().min(0).max(100).optional().describe('Lowest JobRadar score (the Inbox shows 50+, alerts go out at 75+)'),
  max_score: z.number().int().min(0).max(100).optional(),
  country: z.string().optional().describe('Country code or name: PL (Poland), NL (Netherlands), DE (Germany), EE (Estonia), SE (Sweden), IR (Iran)'),
  city: z.string().optional().describe('City name (Warsaw, Amsterdam, Berlin, Tallinn, Stockholm, Tehran, Shiraz, etc.); "remote" for remote posts'),
  stage: z.array(z.enum(['A', 'B', 'C', 'D', 'none'])).optional(),
  role_family: z.string().optional().describe('Part of the role family, e.g. linux_admin, network_admin, soc, devops, it_support'),
  source: z.enum(['hexjobs', 'devitjobs', 'arbeitnow', 'jobtech', 'cvee', 'meetfrank', 'relocateme', 'eures', 'iranestekhdam', 'eestekhdam', 'indeed', 'linkedin']).optional(),
  applied: z.enum(['yes', 'no']).optional().describe('yes: he marked it applied (or interview, offer, rejected); no: not yet'),
  include_hidden: z.boolean().optional().describe('Include roles he hid in the panel (left out by default)'),
  seen_within_days: z.number().int().min(1).max(60).optional().describe('First seen by JobRadar in the last N days'),
  work_mode: z.enum(['remote', 'hybrid', 'onsite']).optional(),
  contract: z.enum(['uop', 'b2b', 'mixed', 'civil']).optional().describe('uop = employment contract (umowa o pracę)'),
  polish: z.enum(['required', 'nice_to_have', 'not_required']).optional().describe('What the post says about Polish'),
  seniority: z.enum(['trainee', 'junior', 'mid', 'senior', 'lead']).optional(),
  welcomes_foreigners: z.boolean().optional().describe('The post welcomes foreigners or mentions visa / work-permit help'),
  max_years_required: z.number().int().min(0).max(15).optional().describe('Years of experience asked for, at most (posts that do not say are kept)'),
  has_salary: z.boolean().optional(),
  title_contains: z.string().optional(),
  text_contains: z.string().optional().describe('A word or phrase in the title or the description'),
});
export type Filters = z.infer<typeof FILTERS>;

export function applyFilters(roles: Role[], filters: Filters, data: JobradarData, now: Date): Role[] {
  const since = filters.seen_within_days ? now.getTime() - filters.seen_within_days * 86_400_000 : null;
  const text = filters.text_contains?.trim() ? data.textMatches(filters.text_contains.trim()) : null;
  const title = filters.title_contains?.trim() ? fold(filters.title_contains.trim()) : null;
  return roles.filter((role) => {
    if (!filters.include_hidden && role.tracker === 'hidden') return false;
    if (filters.min_score !== undefined && (role.score ?? 0) < filters.min_score) return false;
    if (filters.max_score !== undefined && (role.score ?? 0) > filters.max_score) return false;
    if (filters.country && (role.country ?? '').toUpperCase() !== normalizeCountry(filters.country)) return false;
    if (filters.city) {
      const remote = fold(filters.city.trim()) === 'remote' && role.workMode === 'remote';
      if (!remote && !cityMatches(role.city, filters.city)) return false;
    }
    if (filters.stage?.length && !filters.stage.includes((role.stage ?? 'none') as 'A')) return false;
    if (filters.role_family && !fold(role.family ?? '').includes(fold(filters.role_family))) return false;
    if (filters.source && role.source !== filters.source) return false;
    const applied = !!role.tracker && TRACKED.includes(role.tracker);
    if (filters.applied === 'yes' && !applied) return false;
    if (filters.applied === 'no' && applied) return false;
    if (since !== null && Date.parse(role.firstSeen) < since) return false;
    if (filters.work_mode && role.workMode !== filters.work_mode) return false;
    if (filters.contract && role.contract !== filters.contract) return false;
    if (filters.polish && role.polish !== filters.polish) return false;
    if (filters.seniority && role.seniority !== filters.seniority) return false;
    if (filters.welcomes_foreigners !== undefined && role.foreignersSignal !== filters.welcomes_foreigners) return false;
    if (filters.max_years_required !== undefined && role.yearsRequired !== null && role.yearsRequired > filters.max_years_required) return false;
    if (filters.has_salary !== undefined && !!role.salary !== filters.has_salary) return false;
    if (title && !fold(role.title).includes(title)) return false;
    if (text && !text.has(role.id)) return false;
    return true;
  });
}

const GROUPS = ['country', 'city', 'stage', 'role_family', 'source', 'work_mode', 'contract', 'polish', 'seniority', 'seen_day', 'matched_skill', 'missing_skill', 'company'] as const;
type GroupBy = (typeof GROUPS)[number];

function groupKeys(role: Role, by: GroupBy): string[] {
  switch (by) {
    case 'country': return [role.country || 'unknown'];
    case 'city': return [role.city || 'unknown'];
    case 'stage': return [role.stage ?? 'none'];
    case 'role_family': return [role.family ?? 'unknown'];
    case 'source': return [role.source];
    case 'work_mode': return [role.workMode ?? 'unknown'];
    case 'contract': return [role.contract ?? 'unknown'];
    case 'polish': return [role.polish ?? 'unknown'];
    case 'seniority': return [role.seniority ?? 'unknown'];
    case 'seen_day': return [role.firstSeen.slice(0, 10)];
    case 'company': return [role.company || 'unknown'];
    // The rules' keywords count well (one name per skill); the LLM's free text only when a role has none.
    case 'matched_skill': return [...new Set((role.matchedKeywords.length ? role.matchedKeywords : role.matchedSkills).map((skill) => skill.toLowerCase()))];
    case 'missing_skill': return [...new Set((role.missingKeywords.length ? role.missingKeywords : role.missingSkills).map((skill) => skill.toLowerCase()))];
  }
}

export interface ToolDeps {
  data: JobradarData;
  refs: RefBook;
  now: () => Date;
  search: (query: string, limit: number, minScore: number) => Promise<{ id: string; similarity: number }[]>;
  runs: (limit: number) => RunSummary[];
  costs: () => Costs;
  linkedin: () => LinkedInTicks;
  nextDailyRun: () => string;
  onStep: (step: AskStep) => void;
}

/** Wraps a tool body: its time, how many rows it gave, and an error the model can read. */
function track<T>(deps: ToolDeps, name: string, label: (args: T) => string, body: (args: T) => Promise<{ result: unknown; found: number | null }> | { result: unknown; found: number | null }) {
  return async (args: T): Promise<string> => {
    const started = Date.now();
    try {
      const { result, found } = await body(args);
      deps.onStep({ tool: name, label: label(args), found, ms: Date.now() - started, error: null });
      return JSON.stringify(result);
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      deps.onStep({ tool: name, label: label(args), found: null, ms: Date.now() - started, error: message });
      return JSON.stringify({ error: message });
    }
  };
}

function filterLabel(filters: Filters): string {
  const parts = Object.entries(filters)
    .filter(([, value]) => value !== undefined && value !== false && !(Array.isArray(value) && value.length === 0))
    .map(([key, value]) => `${key.replace(/_/g, ' ')} ${Array.isArray(value) ? value.join('/') : value}`);
  return parts.length ? parts.join(', ') : 'all open roles';
}

export function buildTools(deps: ToolDeps): StructuredToolInterface[] {
  const { data, refs } = deps;

  const searchByMeaning = tool(
    track(deps, 'search_by_meaning', (args: { query: string; min_score?: number; limit?: number }) => `searched by meaning: “${args.query}”`, async (args) => {
      const hits = await deps.search(args.query, args.limit ?? 10, args.min_score ?? 0);
      const similarity = new Map(hits.map((hit) => [hit.id, hit.similarity]));
      const roles = data.byIds(hits.map((hit) => hit.id)).filter((role) => role.tracker !== 'hidden');
      return { result: { roles: roles.map((role) => brief(role, refs, { similarity: similarity.get(role.id) })) }, found: roles.length };
    }),
    {
      name: 'search_by_meaning',
      description:
        'Find open roles whose post means something like the query (semantic search over title, company, city and description; English or Polish). Best for kinds of work or skills, e.g. "network monitoring with Linux on shifts". Results are ordered by closeness, not by score.',
      schema: z.object({
        query: z.string().min(2).max(300),
        min_score: z.number().int().min(0).max(100).optional(),
        limit: z.number().int().min(1).max(20).optional(),
      }),
    },
  );

  const findRoles = tool(
    track(deps, 'find_roles', (args: Filters & { sort?: string; limit?: number }) => `filtered roles: ${filterLabel(FILTERS.parse(args))}`, (args) => {
      const matching = applyFilters(data.roles(), FILTERS.parse(args), data, deps.now());
      const sorted = args.sort === 'newest'
        ? matching.sort((a, b) => b.firstSeen.localeCompare(a.firstSeen))
        : matching.sort((a, b) => (b.score ?? 0) - (a.score ?? 0) || b.firstSeen.localeCompare(a.firstSeen));
      const shown = sorted.slice(0, args.limit ?? 15);
      return { result: { total_matching: matching.length, shown: shown.length, roles: shown.map((role) => brief(role, refs)) }, found: matching.length };
    }),
    {
      name: 'find_roles',
      description: 'List open roles by exact filters, best score first (or newest). total_matching is the full count; only `limit` roles are listed.',
      schema: FILTERS.extend({
        sort: z.enum(['score', 'newest']).optional(),
        limit: z.number().int().min(1).max(30).optional(),
      }),
    },
  );

  const countRoles = tool(
    track(deps, 'count_roles', (args: Filters & { group_by: GroupBy; top?: number }) => `counted roles by ${args.group_by.replace(/_/g, ' ')}${filterLabel(FILTERS.parse(args)) === 'all open roles' ? '' : ` (${filterLabel(FILTERS.parse(args))})`}`, (args) => {
      const matching = applyFilters(data.roles(), FILTERS.parse(args), data, deps.now());
      const groups = new Map<string, { roles: number; scoreSum: number }>();
      for (const role of matching) {
        for (const key of groupKeys(role, args.group_by)) {
          const group = groups.get(key) ?? { roles: 0, scoreSum: 0 };
          group.roles += 1;
          group.scoreSum += role.score ?? 0;
          groups.set(key, group);
        }
      }
      const rows = [...groups.entries()]
        .map(([value, group]) => ({ value, roles: group.roles, avg_score: Math.round(group.scoreSum / group.roles) }))
        .sort((a, b) => (args.group_by === 'seen_day' ? b.value.localeCompare(a.value) : b.roles - a.roles))
        .slice(0, args.top ?? 15);
      return { result: { total_matching: matching.length, groups: rows }, found: rows.length };
    }),
    {
      name: 'count_roles',
      description: "Count open roles grouped by a field (with the same filters as find_roles): how many per city, stage, source, day first seen, matched or missing skill (JobRadar's skill keywords) and so on, with the average score.",
      schema: FILTERS.extend({
        group_by: z.enum(GROUPS),
        top: z.number().int().min(1).max(30).optional(),
      }),
    },
  );

  const roleDetails = tool(
    track(deps, 'role_details', (args: { ref: string }) => `read the details of ${args.ref}`, (args) => {
      const role = refs.resolve(args.ref);
      if (!role) throw new Error(`No role ${args.ref} in this conversation: find it with another tool first.`);
      const details = data.details(role.id);
      if (!details) throw new Error(`${args.ref} is no longer in JobRadar.`);
      return {
        result: {
          ...brief(details, refs),
          matched_skills: details.matchedSkills,
          missing_skills: details.missingSkills,
          summary: details.summary,
          why_fit: details.whyFit,
          red_flags: details.redFlags,
          degree: details.degree,
          other_languages: details.otherLanguages,
          foreigners_evidence: details.foreignersEvidence,
          score_parts: details.scoreParts,
          applied_at: details.appliedAt,
          next_action: details.nextAction,
          next_action_date: details.nextActionDate,
          description: details.description,
        },
        found: 1,
      };
    }),
    {
      name: 'role_details',
      description: "One role in full: the LLM's summary, why it fits, matched and missing skills, red flags, the score's parts and the start of the post. Use a ref from an earlier result.",
      schema: z.object({ ref: z.string().describe('A ref such as R3') }),
    },
  );

  const myApplications = tool(
    track(deps, 'my_applications', () => 'read your tracker', () => {
      const rows = data.applications();
      const counts: Record<string, number> = {};
      for (const row of rows) counts[row.status] = (counts[row.status] ?? 0) + 1;
      const shown = rows.filter((row) => row.status !== 'hidden');
      return {
        result: {
          counts,
          applications: shown.map((row) => ({
            status: row.status,
            applied_at: row.appliedAt,
            next_action: row.nextAction,
            next_action_date: row.nextActionDate,
            role: row.role ? brief(row.role, refs) : { note: 'no longer in JobRadar' },
          })),
        },
        found: shown.length,
      };
    }),
    {
      name: 'my_applications',
      description: 'His tracker: roles he applied to (and their stage: applied, interview, offer, rejected) and how many he hid.',
      schema: z.object({}),
    },
  );

  const myProfile = tool(
    track(deps, 'my_profile', () => 'read your JobRadar profile', () => {
      const profile = data.profile();
      return { result: profile ? { profile } : { error: 'profile.yaml not found' }, found: profile ? 1 : 0 };
    }),
    {
      name: 'my_profile',
      description: "His candidate profile from JobRadar (skills, experience, languages, targets): the text JobRadar's LLM compares every post with. Use it for questions about fit or what to learn.",
      schema: z.object({}),
    },
  );

  const runsAndCosts = tool(
    track(deps, 'runs_and_costs', (args: { runs?: number; status?: string }) => `read the last ${args.runs ?? 8}${args.status ? ` ${args.status}` : ''} runs and the costs`, (args) => {
      // Looks back over the last 60 runs when a status is asked for, so "the last partial run" is found.
      const runs = (args.status ? deps.runs(60).filter((run) => run.status === args.status) : deps.runs(60)).slice(0, args.runs ?? 8);
      const costs = deps.costs();
      const linkedin = deps.linkedin();
      return {
        result: {
          next_daily_run: deps.nextDailyRun(),
          runs: runs.map((run) => ({
            started: run.startedAt,
            trigger: run.trigger,
            status: run.status,
            reason: run.reason || null,
            minutes: run.durationMs !== null ? Math.round(run.durationMs / 60000) : null,
            new_roles: run.newJobs,
            sources: run.sources.map((source) => ({ source: source.source, status: source.status, searches: source.searches, new: source.new })),
          })),
          linkedin_ticks: {
            enabled: linkedin.enabled,
            next_tick: linkedin.nextTick,
            paused_until: linkedin.pausedUntil,
            reason: linkedin.reason || null,
            today: linkedin.today,
          },
          llm_costs_usd: {
            today: Number(costs.today.usd.toFixed(4)),
            today_jobradar_calls: costs.today.calls,
            daily_call_cap: costs.today.cap,
            month: Number(costs.month.usd.toFixed(3)),
            month_projected: Number(costs.month.projectedUsd.toFixed(2)),
            credit_left: Number(costs.credit.leftUsd.toFixed(2)),
            per_job: costs.perJobUsd !== null ? Number(costs.perJobUsd.toFixed(5)) : null,
            ask_jobradar_total: Number(costs.ask.usd.toFixed(4)),
          },
        },
        found: runs.length,
      };
    }),
    {
      name: 'runs_and_costs',
      description:
        'JobRadar itself: its latest runs, newest first (status, the reason a run was partial or failed, new roles per source), the LinkedIn ticks, the next run, and LLM spending and credit. Pass status to get only runs with that status, e.g. the last partial ones.',
      schema: z.object({
        runs: z.number().int().min(1).max(15).optional().describe('How many runs to return (default 8)'),
        status: z.enum(['ok', 'partial', 'failed', 'skipped', 'interrupted']).optional(),
      }),
    },
  );

  return [searchByMeaning, findRoles, countRoles, roleDetails, myApplications, myProfile, runsAndCosts];
}
