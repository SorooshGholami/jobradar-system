import { readFileSync, statSync } from 'node:fs';

import { parse } from 'yaml';

/**
 * What the OpenAI billing page said at one moment. The dashboard starts the credit from it and
 * adds the costs of later calls, so its numbers match OpenAI's (which also count calls made
 * outside the daily runs, such as model tests).
 */
export interface CreditCheckpoint {
  creditUsd: number;
  usedUsd: number;
  checkedAt: string;
}

export type ReasoningEffort = 'minimal' | 'low' | 'medium' | 'high';

/** Ask JobRadar (phase 4): which model answers and how much it may spend. */
export interface AskSettings {
  enabled: boolean;
  /** A provider name from JobRadar's llm.providers (its model, address and key name are used). */
  provider: string;
  reasoningEffort: ReasoningEffort;
  maxQuestionsPerDay: number;
  maxUsdPerDay: number;
  /** Model calls one question may take (tool rounds plus the answer). */
  maxModelCalls: number;
}

export const ASK_DEFAULTS: AskSettings = {
  enabled: true,
  provider: 'openai-luna',
  reasoningEffort: 'low',
  maxQuestionsPerDay: 30,
  maxUsdPerDay: 0.1,
  maxModelCalls: 6,
};

/** Ask from Telegram: the chat that may ask (the owner's). The bot token lives in telegram.env. */
export interface TelegramSettings {
  ask: boolean;
  chatId: string | null;
}

export const TELEGRAM_DEFAULTS: TelegramSettings = { ask: true, chatId: null };

export interface ObserverConfig {
  credit: CreditCheckpoint | null;
  ask: AskSettings;
  telegram: TelegramSettings;
}

function readTelegram(tree: Record<string, any> | undefined): TelegramSettings {
  if (!tree || typeof tree !== 'object') return TELEGRAM_DEFAULTS;
  const chat = tree.chat_id;
  return {
    ask: tree.ask !== false,
    chatId: (typeof chat === 'number' || typeof chat === 'string') && /^-?\d+$/.test(String(chat)) ? String(chat) : null,
  };
}

const EFFORTS: ReasoningEffort[] = ['minimal', 'low', 'medium', 'high'];

function readAsk(tree: Record<string, any> | undefined): AskSettings {
  if (!tree || typeof tree !== 'object') return ASK_DEFAULTS;
  const positive = (value: unknown, fallback: number) => (typeof value === 'number' && value > 0 ? value : fallback);
  return {
    enabled: tree.enabled !== false,
    provider: typeof tree.provider === 'string' && tree.provider ? tree.provider : ASK_DEFAULTS.provider,
    reasoningEffort: EFFORTS.includes(tree.reasoning_effort) ? tree.reasoning_effort : ASK_DEFAULTS.reasoningEffort,
    maxQuestionsPerDay: Math.floor(positive(tree.max_questions_per_day, ASK_DEFAULTS.maxQuestionsPerDay)),
    maxUsdPerDay: positive(tree.max_usd_per_day, ASK_DEFAULTS.maxUsdPerDay),
    maxModelCalls: Math.min(12, Math.max(2, Math.floor(positive(tree.max_model_calls, ASK_DEFAULTS.maxModelCalls)))),
  };
}

function readCredit(openai: Record<string, any> | undefined): CreditCheckpoint | null {
  if (!openai || typeof openai.used_usd !== 'number' || !openai.checked_at) return null;
  const checkedAt = new Date(openai.checked_at);
  if (Number.isNaN(checkedAt.getTime())) return null;
  return {
    creditUsd: typeof openai.credit_usd === 'number' ? openai.credit_usd : 5,
    usedUsd: openai.used_usd,
    checkedAt: checkedAt.toISOString().replace(/\.\d{3}Z$/, '+00:00'),
  };
}

export function readObserverConfig(text: string): ObserverConfig {
  const root = (parse(text) ?? {}) as Record<string, any>;
  return { credit: readCredit(root.openai_credit), ask: readAsk(root.ask), telegram: readTelegram(root.telegram) };
}

/** ~/.config/jobradar-observer/config.yaml, read again when it changes. Optional. */
export class ObserverConfigFile {
  private cache: { key: string; value: ObserverConfig } | null = null;

  constructor(private readonly path: string) {}

  get(): ObserverConfig {
    try {
      const info = statSync(this.path);
      const key = `${info.size}:${info.mtimeMs}`;
      if (this.cache?.key !== key) this.cache = { key, value: readObserverConfig(readFileSync(this.path, 'utf8')) };
      return this.cache.value;
    } catch {
      return { credit: null, ask: ASK_DEFAULTS, telegram: TELEGRAM_DEFAULTS };
    }
  }
}
