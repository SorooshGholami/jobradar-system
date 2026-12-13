import { readFileSync, statSync } from 'node:fs';

import { parse } from 'yaml';

/** One of llm.providers: an OpenAI-compatible endpoint and the name of its key in JobRadar's .env. */
export interface LlmProvider {
  name: string;
  model: string;
  baseUrl: string | null;
  apiKeyEnv: string | null;
  reasoningEffort: string | null;
}

/** The few JobRadar settings the observer shows. Defaults are JobRadar's own. */
export interface JobradarConfig {
  timezone: string;
  llmCallsPerDay: number;
  llmStopAfterMinutes: number;
  providers: LlmProvider[];
  /** run.required_country: nothing goes online unless the public IP is in it ("" = no check). */
  requiredCountry: string;
  minScore: number;
  notifyScore: number;
  hexjobsDetailsPerRun: number;
  linkedinMaxRetries: number;
  /** schedule.days_off, lower case (JobRadar runs nothing automatic on them). */
  daysOff: string[];
  /** JobRadar's panel (panel.host and panel.port): the page's links go there. */
  panelUrl: string;
}

const DEFAULTS: JobradarConfig = {
  timezone: 'Europe/Warsaw',
  llmCallsPerDay: 300,
  llmStopAfterMinutes: 100,
  providers: [],
  requiredCountry: 'US',
  minScore: 50,
  notifyScore: 75,
  hexjobsDetailsPerRun: 250,
  linkedinMaxRetries: 2,
  daysOff: ['friday'],
  panelUrl: 'http://127.0.0.1:8765',
};

/** panel.host / panel.port as a URL; the panel only listens on the loopback interface. */
function panelUrl(panel: Tree | undefined): string {
  const host = typeof panel?.host === 'string' && panel.host.trim() ? panel.host.trim() : '127.0.0.1';
  const port = Number.isInteger(panel?.port) ? panel?.port : 8765;
  return `http://${host.includes(':') ? `[${host}]` : host}:${port}`;
}

type Tree = Record<string, any>;

export function readConfig(text: string): JobradarConfig {
  const root = (parse(text) ?? {}) as Tree;
  const run = root.run ?? {};
  const llm = root.llm ?? {};
  const sources = root.sources ?? {};
  const pick = <T>(value: unknown, fallback: T): T => (value === undefined || value === null ? fallback : (value as T));
  return {
    timezone: pick(run.timezone, DEFAULTS.timezone),
    llmCallsPerDay: pick(llm.max_calls_per_day, DEFAULTS.llmCallsPerDay),
    llmStopAfterMinutes: pick(run.llm_stop_after_minutes, DEFAULTS.llmStopAfterMinutes),
    providers: Array.isArray(llm.providers)
      ? llm.providers.map((item: Tree) => ({
          name: String(item.name),
          model: String(item.model),
          baseUrl: typeof item.base_url === 'string' ? item.base_url : null,
          apiKeyEnv: typeof item.api_key_env === 'string' ? item.api_key_env : null,
          reasoningEffort: typeof item.reasoning_effort === 'string' ? item.reasoning_effort : null,
        }))
      : DEFAULTS.providers,
    requiredCountry: typeof run.required_country === 'string' ? run.required_country.trim().toUpperCase() : DEFAULTS.requiredCountry,
    minScore: pick(root.panel?.default_min_score, DEFAULTS.minScore),
    notifyScore: pick(root.notify?.min_score, DEFAULTS.notifyScore),
    hexjobsDetailsPerRun: pick(sources.hexjobs?.max_details_per_run, DEFAULTS.hexjobsDetailsPerRun),
    linkedinMaxRetries: pick(sources.linkedin?.max_retries, DEFAULTS.linkedinMaxRetries),
    daysOff: Array.isArray(root.schedule?.days_off) ? root.schedule.days_off.map((day: unknown) => String(day).toLowerCase()) : DEFAULTS.daysOff,
    panelUrl: panelUrl(root.panel),
  };
}

export class ConfigFile {
  private cache: { key: string; config: JobradarConfig } | null = null;

  constructor(private readonly path: string) {}

  get(): JobradarConfig {
    try {
      const info = statSync(this.path);
      const key = `${info.size}:${info.mtimeMs}`;
      if (this.cache?.key !== key) this.cache = { key, config: readConfig(readFileSync(this.path, 'utf8')) };
      return this.cache.config;
    } catch {
      return this.cache?.config ?? DEFAULTS;
    }
  }
}
