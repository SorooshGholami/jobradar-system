import { readFileSync } from 'node:fs';

/**
 * The country this machine's traffic leaves from, the same check as JobRadar's netcheck.py: one
 * HTTPS request to Cloudflare's trace page. Nothing goes to the model when the VPN is down.
 */
export const TRACE_URL = 'https://www.cloudflare.com/cdn-cgi/trace';

export type CountryLookup = () => Promise<string | null>;

export function parseTrace(text: string): string | null {
  for (const line of text.split(/\r?\n/)) {
    if (!line.startsWith('loc=')) continue;
    const code = line.slice(4).trim().toUpperCase();
    // Cloudflare uses XX for unknown and T1 for Tor: neither is a country.
    return /^[A-Z]{2}$/.test(code) && code !== 'XX' ? code : null;
  }
  return null;
}

export const ipCountry: CountryLookup = async () => {
  try {
    const response = await fetch(TRACE_URL, { headers: { 'User-Agent': 'JobRadar-Observer/0.4' }, signal: AbortSignal.timeout(10_000) });
    return parseTrace((await response.text()).slice(0, 4096));
  } catch {
    return null;
  }
};

/** One value from JobRadar's .env (KEY=value lines). Read for each question; never logged or returned. */
export function readEnvValue(path: string, name: string): string | null {
  let text: string;
  try {
    text = readFileSync(path, 'utf8');
  } catch {
    return null;
  }
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith('#')) continue;
    const eq = line.indexOf('=');
    if (eq < 0 || line.slice(0, eq).replace(/^export\s+/, '').trim() !== name) continue;
    let value = line.slice(eq + 1).trim();
    if (value.length >= 2 && (value[0] === '"' || value[0] === "'") && value.endsWith(value[0])) value = value.slice(1, -1);
    return value || null;
  }
  return null;
}

/** Error text safe to store and show: anything shaped like an API key or a bot token is cut. */
export function redact(text: string): string {
  return text
    .replace(/\b(sk-|AIza)[A-Za-z0-9_-]{6,}/g, '$1…')
    .replace(/\b(bot)?\d{6,12}:[A-Za-z0-9_-]{20,}/g, '$1…:…')
    .slice(0, 400);
}
