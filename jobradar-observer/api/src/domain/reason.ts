import type { SourceRunRow } from './types';

export const SOURCE_NAMES: Record<string, string> = {
  pracuj: 'pracuj.pl',
  hexjobs: 'Hexjobs',
  devitjobs: 'DevITjobs',
  arbeitnow: 'Arbeitnow',
  jobtech: 'JobTech',
  cvee: 'CV.ee',
  meetfrank: 'MeetFrank',
  relocateme: 'Relocate.me',
  eures: 'EURES',
  iranestekhdam: 'IranEstekhdam',
  eestekhdam: 'E-Estekhdam',
  indeed: 'Indeed',
  linkedin: 'LinkedIn',
};

export const SOURCE_COUNTRIES: Record<string, string> = {
  pracuj: 'PL',
  hexjobs: 'PL · DE · NL',
  devitjobs: 'NL · DE',
  arbeitnow: 'DE',
  jobtech: 'SE',
  cvee: 'EE',
  meetfrank: 'PL · NL · DE · EE · SE',
  relocateme: 'PL · NL · DE · EE · SE',
  eures: 'NL · DE · EE',
  iranestekhdam: 'IR',
  eestekhdam: 'IR',
  indeed: 'PL · NL · DE · SE',
  linkedin: 'PL · NL · DE · EE · SE',
};

/**
 * Why a run is partial or failed, in a few words from its source rows ("" for an ok run).
 * The same wording as JobRadar's panel (jobradar_panel.store.run_reason).
 */
export function runReason(status: string, rows: SourceRunRow[]): string {
  if (status !== 'partial' && status !== 'failed') return '';
  const bySource = new Map<string, SourceRunRow[]>();
  for (const row of rows) bySource.set(row.source, [...(bySource.get(row.source) ?? []), row]);
  const reasons: string[] = [];
  const noIp: string[] = [];
  for (const [source, list] of [...bySource.entries()].sort(([a], [b]) => a.localeCompare(b))) {
    const name = SOURCE_NAMES[source] ?? source;
    if (list.some((row) => row.error === 'ip_check_failed')) {
      noIp.push(name);
      continue;
    }
    const left = list.filter((row) => row.status !== 'ok' && row.error !== 'disabled' && row.error !== 'trickle');
    if (left.length === 0) continue;
    const whole = list.length === 1 && list[0].query === '*';
    let what: string;
    if (list.some((row) => row.status === 'blocked')) {
      what = list.some((row) => (row.error ?? '').includes('429')) ? 'rate limited (429)' : 'blocked';
    } else if (list.some((row) => row.status === 'error')) {
      what = whole ? 'failed' : 'had errors';
    } else {
      what = 'stopped';
    }
    reasons.push(`${name} ${what}` + (whole ? '' : `, ${left.length} of ${list.length} searches not done`));
  }
  if (noIp.length) reasons.push(`${noIp.join(' and ')} not run (IP check failed)`);
  if (reasons.length === 0 && status === 'partial') reasons.push('LLM step cut short');
  return reasons.join('; ');
}
