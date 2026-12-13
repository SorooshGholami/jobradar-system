import { homedir } from 'node:os';
import { join, resolve } from 'node:path';

/** Where the observer listens and where JobRadar keeps its files. Everything here is read only. */
export interface Settings {
  host: string;
  port: number;
  /** ~/.local/share/jobradar: jobradar.db, tracker.db, scheduler.log, run.lock */
  dataDir: string;
  /** ~/.config/jobradar/config.yaml (LLM budget, providers, Inbox minimum score) */
  configPath: string;
  /** ~/.config/jobradar-observer/config.yaml: the OpenAI credit checkpoint (optional) */
  observerConfigPath: string;
  /** Built web app served at / */
  webDist: string;
  /** The earliest local time of JobRadar's daily run (its schedule.daily_at); used only until the
   * panel has written schedule_state.json. */
  dailyAt: string;
  /** Qdrant's REST API (phase 3 search). */
  qdrantUrl: string;
  /** The embedding model's files (~/.local/share/jobradar-observer/models). */
  modelDir: string;
  /** The observer's own data (search index state, logs). */
  observerDataDir: string;
}

function expand(path: string): string {
  return path.startsWith('~/') ? join(homedir(), path.slice(2)) : path;
}

export function loadSettings(env: NodeJS.ProcessEnv = process.env): Settings {
  return {
    host: env.OBSERVER_HOST ?? '127.0.0.1',
    port: Number(env.OBSERVER_PORT ?? 8770),
    dataDir: expand(env.JOBRADAR_DATA ?? '~/.local/share/jobradar'),
    configPath: expand(env.JOBRADAR_CONFIG ?? '~/.config/jobradar/config.yaml'),
    observerConfigPath: expand(env.OBSERVER_CONFIG ?? '~/.config/jobradar-observer/config.yaml'),
    webDist: resolve(env.OBSERVER_WEB ?? join(__dirname, '..', '..', 'web', 'dist')),
    dailyAt: env.OBSERVER_DAILY_AT ?? '09:00',
    qdrantUrl: env.OBSERVER_QDRANT ?? 'http://127.0.0.1:6333',
    modelDir: expand(env.OBSERVER_MODELS ?? '~/.local/share/jobradar-observer/models'),
    observerDataDir: expand(env.OBSERVER_DATA ?? '~/.local/share/jobradar-observer'),
  };
}

export const SETTINGS = Symbol('SETTINGS');
