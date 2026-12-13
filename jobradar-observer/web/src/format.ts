import type { Overview } from './api';

const sameDay = (a: Date, b: Date) => a.toDateString() === b.toDateString();

/** "today 10:09", "yesterday 09:30", "tomorrow 09:00" or "11 Oct 09:30", in this computer's time zone. */
export function when(iso: string | null, now = new Date()): string {
  if (!iso) return '';
  const at = new Date(iso);
  const time = at.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
  if (sameDay(at, now)) return `today ${time}`;
  const shifted = (days: number) => {
    const day = new Date(now);
    day.setDate(now.getDate() + days);
    return day;
  };
  if (sameDay(at, shifted(-1))) return `yesterday ${time}`;
  if (sameDay(at, shifted(1))) return `tomorrow ${time}`;
  return `${at.toLocaleDateString('en-GB', { day: 'numeric', month: 'short' })} ${time}`;
}

/** The top bar's daily-run line. JobRadar 1.16.0 starts the run 15 minutes after the computer
 * starts or wakes, so past today's run only the earliest next start is known. */
export function dailyLine(overview: Pick<Overview, 'daily' | 'nextRunAt'>, now = new Date()): string {
  const daily = overview.daily;
  const next = when(overview.nextRunAt, now);
  const later = daily ? `, ${daily.startupDelayMinutes} min after start-up` : '';
  switch (daily?.state) {
    case 'running':
      return 'Daily run in progress';
    case 'done':
      return `Today's daily run done · next from ${next}${later}`;
    case 'day_off':
      return `Day off · next daily run from ${next}${later}`;
    case 'closed':
      return `No daily run today (on too late) · next from ${next}${later}`;
    default:
      return `Next daily run ${next}`;
  }
}

export function clock(iso: string): string {
  return new Date(iso).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
}

export function duration(ms: number | null): string {
  if (ms === null || !Number.isFinite(ms)) return '';
  const minutes = Math.round(ms / 60000);
  if (minutes < 1) return `${Math.max(1, Math.round(ms / 1000))} s`;
  if (minutes < 60) return `${minutes} min`;
  return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

export function usd(value: number, digits?: number): string {
  const places = digits ?? (Math.abs(value) < 1 ? 3 : 2);
  return `$${value.toFixed(places)}`;
}

export function count(value: number): string {
  return Math.round(value).toLocaleString('en-US');
}

export function tokens(value: number): string {
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(1)}M`;
  if (value >= 1_000) return `${Math.round(value / 1_000)}k`;
  return String(value);
}

export function trigger(value: string): string {
  return ({ scheduler: 'Daily task', panel: 'Run now', retry: 'LinkedIn retry', trickle: 'LinkedIn tick', catch_up: 'Catch-up', cli: 'Command line' } as Record<string, string>)[value] ?? value;
}

export type Tone = 'ok' | 'warn' | 'error' | 'off' | 'idle' | 'running' | 'waiting' | 'info';

export function runTone(status: string): Tone {
  return ({ ok: 'ok', partial: 'warn', failed: 'error', skipped: 'error', running: 'running', interrupted: 'warn' } as Record<string, Tone>)[status] ?? 'idle';
}
