import { readFileSync } from 'node:fs';

import { ReadonlyDb } from '../sources/readonly-db';

/** Tracker statuses that mean he applied (jobradar_panel.store.PIPELINE). */
export const TRACKED = ['applied', 'interview', 'offer', 'rejected'];
const CANONICAL = '(j.canonical_id IS NULL OR j.canonical_id = j.id)';

/** One open role as the Ask tools see it: JobRadar's columns plus the LLM's (or the rules') reading. */
export interface Role {
  id: string;
  title: string;
  company: string | null;
  city: string | null;
  country: string | null;
  source: string;
  url: string;
  firstSeen: string;
  score: number | null;
  stage: string | null;
  family: string | null;
  /** analysis.status: llm, rules_only or skipped (the rules dropped it before the LLM). */
  analysis: string | null;
  workMode: string | null;
  contract: string | null;
  polish: string | null;
  seniority: string | null;
  yearsRequired: number | null;
  foreignersSignal: boolean;
  salary: string | null;
  matchedSkills: string[];
  missingSkills: string[];
  /** The rules' skills, from a fixed keyword list: what counting by skill uses (the LLM's are free text). */
  matchedKeywords: string[];
  missingKeywords: string[];
  /** The tracker's status: applied, interview, offer, rejected or hidden. */
  tracker: string | null;
  /** Hexjobs' expiration date (raw_json.expires_at), when the board gives one. */
  expiresAt: string | null;
  /** JobRadar's CV choice for the role (CV-1 / CV-2 / CV-3), from its LLM. */
  cvVersion: string | null;
}

export interface RoleDetails extends Role {
  summary: string | null;
  whyFit: string | null;
  redFlags: string[];
  degree: string | null;
  otherLanguages: string[];
  foreignersEvidence: string | null;
  scoreParts: string[];
  description: string | null;
  appliedAt: string | null;
  nextAction: string | null;
  nextActionDate: string | null;
}

interface RoleRow {
  id: string;
  title: string;
  company: string | null;
  city: string | null;
  country: string | null;
  source: string;
  url: string;
  first_seen_at: string;
  salary_min: number | null;
  salary_max: number | null;
  salary_currency: string | null;
  salary_period: string | null;
  score: number | null;
  stage: string | null;
  role_family: string | null;
  status: string | null;
  llm_json: string | null;
  rules_json: string | null;
  expires_at: string | null;
}

type Tree = Record<string, any>;

function parse(text: string | null): Tree {
  if (!text) return {};
  try {
    return (JSON.parse(text) ?? {}) as Tree;
  } catch {
    return {};
  }
}

const known = (value: unknown): string | null => (typeof value === 'string' && value && value !== 'unknown' ? value : null);
const strings = (value: unknown): string[] => (Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : []);

function salaryText(min: number | null, max: number | null, currency: string | null, period: string | null): string | null {
  if (min === null && max === null) return null;
  const amount = min !== null && max !== null && min !== max ? `${min}–${max}` : String(min ?? max);
  const per = period && period !== 'unknown' ? `/${period}` : '';
  return `${amount} ${currency ?? ''}${per}`.replace(/\s+\//, '/').trim();
}

export function toRole(row: RoleRow, tracker: Map<string, string>): Role {
  const llm = parse(row.llm_json);
  const rules = parse(row.rules_json);
  const pick = (key: string) => known(llm[key]) ?? known(rules[key]);
  const llmSalary = llm.salary as Tree | undefined;
  return {
    id: row.id,
    title: row.title,
    company: row.company,
    city: row.city,
    country: row.country ? row.country.toUpperCase() : null,
    source: row.source,
    url: row.url,
    firstSeen: row.first_seen_at,
    score: row.score,
    stage: row.stage,
    family: row.role_family,
    analysis: row.status,
    workMode: pick('work_mode'),
    contract: pick('contract'),
    polish: pick('polish'),
    seniority: known(llm.seniority) ?? (rules.junior_signal === true ? 'junior' : null),
    yearsRequired: typeof llm.years_required === 'number' ? llm.years_required : typeof rules.years_required === 'number' ? rules.years_required : null,
    foreignersSignal: llm.foreigners_signal === true || (llm.foreigners_signal === undefined && rules.foreigners_signal === true),
    salary:
      salaryText(row.salary_min, row.salary_max, row.salary_currency, row.salary_period) ??
      (llmSalary ? salaryText(llmSalary.min ?? null, llmSalary.max ?? null, llmSalary.currency ?? null, llmSalary.period ?? null) : null),
    matchedSkills: strings(llm.matched_skills).length ? strings(llm.matched_skills) : strings(rules.matched_skills),
    missingSkills: strings(llm.missing_skills).length ? strings(llm.missing_skills) : strings(rules.missing_skills),
    matchedKeywords: strings(rules.matched_skills),
    missingKeywords: strings(rules.missing_skills),
    tracker: tracker.get(row.id) ?? null,
    expiresAt: typeof row.expires_at === 'string' && row.expires_at ? row.expires_at : null,
    cvVersion: known(llm.cv_version),
  };
}

/** Lower case, no Polish marks: "Kraków" and "krakow" match, "Łódź" and "lodz" too. */
export function fold(text: string): string {
  return text.toLowerCase().replace(/ł/g, 'l').normalize('NFD').replace(/[̀-ͯ]/g, '');
}

const CITY_ALIASES: Record<string, string> = {
  warsaw: 'warszawa',
  cracow: 'krakow',
  remote: 'zdalnie',
  tricity: 'gdansk',
  munich: 'munchen',
  cologne: 'koln',
  gothenburg: 'goteborg',
  'the hague': 'den haag',
};

export function cityMatches(city: string | null, wanted: string): boolean {
  const want = fold(wanted.trim());
  const target = CITY_ALIASES[want] ?? want;
  return !!city && fold(city).includes(target);
}

// json_valid first: a few raw_json values are not valid JSON, and json_extract would fail the query.
const EXPIRES = "CASE WHEN json_valid(j.raw_json) THEN json_extract(j.raw_json, '$.expires_at') END AS expires_at";

/** Reads JobRadar's roles and tracker for the Ask tools. Read only, like the rest of the observer. */
export class JobradarData {
  constructor(
    private readonly jobs: ReadonlyDb,
    private readonly tracker: ReadonlyDb,
    private readonly profilePath: string,
  ) {}

  private countryExpr(): string {
    try {
      const cols = this.jobs.all<{ name: string }>('PRAGMA table_info(jobs)');
      return cols.some((col) => col.name === 'country') ? 'j.country' : 'NULL AS country';
    } catch {
      return 'NULL AS country';
    }
  }

  private selectSql(extra = ''): string {
    return `SELECT j.id, j.title, j.company, j.city, ${this.countryExpr()}, j.source, j.url, j.first_seen_at${extra},
                   j.salary_min, j.salary_max, j.salary_currency, j.salary_period,
                   a.score, a.stage, a.role_family, a.status, a.llm_json, a.rules_json, ${EXPIRES}
            FROM jobs j LEFT JOIN analysis a ON a.job_id = j.id`;
  }

  trackerStatuses(): Map<string, string> {
    try {
      return new Map(this.tracker.all<{ job_id: string; status: string }>('SELECT job_id, status FROM applications').map((row) => [row.job_id, row.status]));
    } catch {
      return new Map(); // no tracker yet
    }
  }

  /** Every open role (copies of the same post on other boards left out). About 3,000 rows. */
  roles(): Role[] {
    const tracker = this.trackerStatuses();
    return this.jobs.all<RoleRow>(`${this.selectSql()} WHERE ${CANONICAL}`).map((row) => toRole(row, tracker));
  }

  byIds(ids: string[]): Role[] {
    if (ids.length === 0) return [];
    const tracker = this.trackerStatuses();
    const rows = this.jobs.all<RoleRow>(`${this.selectSql()} WHERE j.id IN (${ids.map(() => '?').join(', ')})`, ...ids);
    const found = new Map(rows.map((row) => [row.id, toRole(row, tracker)]));
    return ids.map((id) => found.get(id)).filter((role): role is Role => !!role);
  }

  /** Ids of roles whose description or title holds `text` (folded, so Polish marks do not matter). */
  textMatches(text: string): Set<string> {
    const want = fold(text);
    const rows = this.jobs.all<{ id: string; title: string; description: string | null }>(`SELECT j.id, j.title, j.description FROM jobs j WHERE ${CANONICAL}`);
    return new Set(rows.filter((row) => fold(`${row.title} ${row.description ?? ''}`).includes(want)).map((row) => row.id));
  }

  /** One role in full; the description is cut at `descriptionChars`. */
  details(id: string, descriptionChars = 2500): RoleDetails | null {
    const tracker = this.trackerStatuses();
    const row = this.jobs.get<RoleRow & { description: string | null; breakdown_json: string | null }>(
      `${this.selectSql(', j.description, a.breakdown_json')} WHERE j.id = ?`,
      id,
    );
    if (!row) return null;
    const llm = parse(row.llm_json);
    const breakdown = parse(row.breakdown_json);
    let application: { applied_at: string | null; next_action: string | null; next_action_date: string | null } | undefined;
    try {
      application = this.tracker.get('SELECT applied_at, next_action, next_action_date FROM applications WHERE job_id = ?', id);
    } catch {
      application = undefined;
    }
    return {
      ...toRole(row, tracker),
      summary: known(llm.summary),
      whyFit: known(llm.why_fit),
      redFlags: strings(llm.red_flags),
      degree: known(llm.degree_required),
      otherLanguages: Array.isArray(llm.other_languages)
        ? llm.other_languages.map((item: Tree) => [item.language, item.level, item.required ? 'required' : 'optional'].filter(Boolean).join(' '))
        : [],
      foreignersEvidence: known(llm.foreigners_evidence),
      scoreParts: Array.isArray(breakdown.parts) ? breakdown.parts.map((part: Tree) => String(part.label)) : [],
      description: row.description ? row.description.slice(0, descriptionChars) : null,
      appliedAt: application?.applied_at ?? null,
      nextAction: application?.next_action ?? null,
      nextActionDate: application?.next_action_date ?? null,
    };
  }

  /** His tracker: what he applied to and what he hid (notes are left out). */
  applications(): { status: string; appliedAt: string | null; nextAction: string | null; nextActionDate: string | null; role: Role | null; jobId: string }[] {
    let rows: { job_id: string; status: string; applied_at: string | null; next_action: string | null; next_action_date: string | null }[];
    try {
      rows = this.tracker.all('SELECT job_id, status, applied_at, next_action, next_action_date FROM applications ORDER BY updated_at DESC');
    } catch {
      return [];
    }
    const roles = new Map(this.byIds(rows.map((row) => row.job_id)).map((role) => [role.id, role]));
    return rows.map((row) => ({
      jobId: row.job_id,
      status: row.status,
      appliedAt: row.applied_at,
      nextAction: row.next_action,
      nextActionDate: row.next_action_date,
      role: roles.get(row.job_id) ?? null,
    }));
  }

  /** JobRadar's candidate profile (profile.yaml), the text its LLM compares every post with. */
  profile(): string | null {
    try {
      return readFileSync(this.profilePath, 'utf8').slice(0, 6000);
    } catch {
      return null;
    }
  }
}
