import { readFileSync, writeFileSync, mkdirSync, renameSync } from 'node:fs';
import { dirname } from 'node:path';

import { Inject, Injectable, type OnModuleDestroy, type OnModuleInit } from '@nestjs/common';

import type { AskRecord, TelegramStatus } from '../domain/types';
import { AskService } from './ask.service';
import { readEnvValue, redact } from './guard';

export const TELEGRAM_PARTS = Symbol('TELEGRAM_PARTS');
export interface TelegramParts {
  /** Off in tests: they call tick() by hand. */
  run: boolean;
  fetch: typeof fetch;
  /** ~/.config/jobradar-observer/telegram.env: TELEGRAM_BOT_TOKEN=..., written by the owner. */
  tokenPath: string;
  /** Where the next update id is kept, so a restart answers nothing twice. */
  offsetPath: string;
  sleep: (ms: number) => Promise<void>;
}

interface Update {
  update_id: number;
  message?: { message_id: number; text?: string; chat?: { id: number } };
}

/** A new message within this long after the last answer follows it up. */
const FOLLOW_UP_MS = 30 * 60_000;
const MAX_MESSAGE = 4000;

const HELP = [
  '<b>Ask JobRadar</b>',
  'Ask anything about your roles, runs or costs, in English or Persian.',
  'A message within 30 minutes of my last answer follows it up; start with /new for a new topic.',
  'The same daily limits as on the dashboard apply.',
].join('\n');

export function escapeHtml(text: string): string {
  return text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

/** An answer as a Telegram HTML message: [R3] become numbers, the cited roles are listed with links. */
export function telegramAnswer(record: AskRecord): string {
  if (record.status !== 'done') return `⚠️ ${escapeHtml(record.error ?? 'No answer came.')}`;
  const numbers = new Map(record.roles.map((role, index) => [role.ref, index + 1]));
  const body = escapeHtml(record.answer ?? '')
    .replace(/\[(R\d+)\]/g, (_whole, ref: string) => (numbers.has(ref) ? `[${numbers.get(ref)}]` : ''))
    .replace(/\*\*([^*\n]+)\*\*/g, '<b>$1</b>')
    .replace(/^\s*[-*•]\s+/gm, '• ');
  const roles = record.roles.slice(0, 10).map((role, index) => {
    const where = [role.company, role.city].filter(Boolean).join(', ');
    const url = role.url.replace(/&/g, '&amp;').replace(/"/g, '&quot;');
    return `${index + 1}. <a href="${url}">${escapeHtml(role.title)}</a>${where ? ` · ${escapeHtml(where)}` : ''}${role.score !== null ? ` · ${role.score}` : ''}${role.applied ? ' · applied' : ''}`;
  });
  const foot = `<i>${record.modelCalls} model call${record.modelCalls === 1 ? '' : 's'} · $${record.usd.toFixed(4)}</i>`;
  const tail = [roles.length ? `\n${roles.join('\n')}` : '', `\n${foot}`].join('');
  const room = MAX_MESSAGE - tail.length;
  // Cut the answer, not the role links, when it is too long (rare: answers are short).
  const text = body.length > room ? `${body.slice(0, Math.max(0, room - 2)).replace(/<[^>]*$/, '')}…` : body;
  return `${text}\n${tail}`;
}

/**
 * Ask JobRadar from Telegram. Telegram cannot reach this computer (no public address), so the
 * observer asks Telegram for new messages (long polling) with the owner's bot. Only his chat
 * (telegram.chat_id) is answered; everything else is ignored. The token stays in its own file;
 * it is never logged, stored elsewhere or shown.
 */
@Injectable()
export class TelegramService implements OnModuleInit, OnModuleDestroy {
  private stopped = false;
  private offset: number | null = null;
  private lastMessageAt: string | null = null;
  private lastError: string | null = null;

  constructor(
    @Inject(TELEGRAM_PARTS) private readonly parts: TelegramParts,
    private readonly asker: AskService,
  ) {}

  onModuleInit(): void {
    if (this.parts.run) void this.loop();
  }

  onModuleDestroy(): void {
    this.stopped = true;
  }

  private token(): string | null {
    return readEnvValue(this.parts.tokenPath, 'TELEGRAM_BOT_TOKEN');
  }

  status(): TelegramStatus {
    const config = this.asker.settings().telegram;
    return { enabled: config.ask && !!config.chatId, ready: !!this.token(), chatId: config.chatId, lastMessageAt: this.lastMessageAt, lastError: this.lastError };
  }

  private async api<T>(token: string, method: string, body: Record<string, unknown>, timeoutMs = 20_000): Promise<T> {
    const response = await this.parts.fetch(`https://api.telegram.org/bot${token}/${method}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(timeoutMs),
    });
    const answer = (await response.json().catch(() => ({ ok: false, description: `HTTP ${response.status}` }))) as { ok: boolean; result?: T; description?: string; error_code?: number };
    if (!answer.ok) throw new Error(`Telegram ${method}: ${answer.error_code ?? response.status} ${answer.description ?? ''}`.trim());
    return answer.result as T;
  }

  private loadOffset(): number | null {
    try {
      const value = (JSON.parse(readFileSync(this.parts.offsetPath, 'utf8')) as { offset?: unknown }).offset;
      return typeof value === 'number' ? value : null;
    } catch {
      return null;
    }
  }

  private saveOffset(): void {
    mkdirSync(dirname(this.parts.offsetPath), { recursive: true });
    const temporary = `${this.parts.offsetPath}.tmp`;
    writeFileSync(temporary, JSON.stringify({ offset: this.offset }));
    renameSync(temporary, this.parts.offsetPath);
  }

  private async loop(): Promise<void> {
    while (!this.stopped) {
      const wait = await this.tick();
      if (wait > 0 && !this.stopped) await this.parts.sleep(wait);
    }
  }

  /** One round of polling; returns how long to wait before the next one (0 right after a long poll). */
  async tick(pollSeconds = 50): Promise<number> {
    const config = this.asker.settings().telegram;
    const token = this.token();
    if (!config.ask || !config.chatId || !token) return 60_000;
    try {
      if (this.offset === null) {
        this.offset = this.loadOffset();
        if (this.offset === null) {
          // First start: messages sent to the bot before Ask was switched on are not answered.
          const last = await this.api<Update[]>(token, 'getUpdates', { offset: -1, timeout: 0 });
          this.offset = last.length ? last[last.length - 1].update_id + 1 : 0;
          this.saveOffset();
        }
      }
      const updates = await this.api<Update[]>(token, 'getUpdates', { offset: this.offset, timeout: pollSeconds, allowed_updates: ['message'] }, (pollSeconds + 20) * 1000);
      for (const update of updates) {
        this.offset = update.update_id + 1;
        this.saveOffset();
        await this.handle(token, config.chatId, update);
      }
      this.lastError = null;
      return 0;
    } catch (error) {
      this.lastError = redact(error instanceof Error ? error.message : String(error));
      return 30_000;
    }
  }

  private async handle(token: string, chatId: string, update: Update): Promise<void> {
    const message = update.message;
    if (!message?.text || String(message.chat?.id) !== chatId) return; // only his chat is answered
    this.lastMessageAt = new Date().toISOString();
    const send = (text: string) => this.api(token, 'sendMessage', { chat_id: chatId, text, parse_mode: 'HTML', disable_web_page_preview: true });
    const text = message.text.trim();
    if (/^\/(start|help)\b/i.test(text)) {
      await send(HELP);
      return;
    }
    let question = text;
    let parentId: string | null = null;
    if (/^\/new\b/i.test(text)) question = text.replace(/^\/new\b/i, '').trim();
    else {
      const last = this.asker.lastFrom('telegram');
      if (last?.status === 'done' && last.finishedAt && Date.parse(this.asker.now()) - Date.parse(last.finishedAt) < FOLLOW_UP_MS) parentId = last.id;
    }
    if (!question) {
      await send(HELP);
      return;
    }
    let record: AskRecord;
    try {
      record = this.asker.ask(question, { parentId, source: 'telegram' });
    } catch (error) {
      await send(`⚠️ ${escapeHtml(error instanceof Error ? error.message : String(error))}`);
      return;
    }
    const typing = () => this.api(token, 'sendChatAction', { chat_id: chatId, action: 'typing' }).catch(() => undefined);
    await typing();
    const timer = setInterval(() => void typing(), 5000);
    try {
      await this.asker.idle();
    } finally {
      clearInterval(timer);
    }
    await send(telegramAnswer(this.asker.get(record.id)));
  }
}
