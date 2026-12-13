import { randomUUID } from 'node:crypto';
import { dirname, join } from 'node:path';

import { ChatOpenAI } from '@langchain/openai';
import { BadRequestException, ConflictException, HttpException, HttpStatus, Inject, Injectable, NotFoundException, type OnModuleDestroy, type OnModuleInit } from '@nestjs/common';

import { KIT_SCHEMA, type KitWriter } from '../apply/kit';
import { callCost } from '../domain/prices';
import type { AskOverview, AskRecord, AskSource, AskStep } from '../domain/types';
import { CLOCK, ObserverService, type Clock } from '../observer.service';
import { SearchService } from '../search/search.service';
import { SETTINGS, type Settings } from '../settings';
import { ConfigFile, type LlmProvider } from '../sources/jobradar-config';
import { ObserverConfigFile, type ReasoningEffort } from '../sources/observer-config';
import { ReadonlyDb } from '../sources/readonly-db';
import { runAgent, usageOf, type ToolCallingModel } from './agent';
import { ipCountry, readEnvValue, redact, type CountryLookup } from './guard';
import { JobradarData } from './jobradar-data';
import { QUESTION_STORE, QuestionStore } from './question-store';
import { buildTools, RefBook } from './tools';

// Nothing from Ask goes to LangSmith: tracing stays off whatever the environment says.
process.env.LANGSMITH_TRACING = 'false';
process.env.LANGCHAIN_TRACING_V2 = 'false';

export interface ModelOptions {
  provider: LlmProvider;
  apiKey: string;
  reasoningEffort: ReasoningEffort;
}

export const ASK_PARTS = Symbol('ASK_PARTS');
export interface AskParts {
  country: CountryLookup;
  /** Builds the chat model for one question (ChatOpenAI; a fake in tests). */
  model: (options: ModelOptions) => ToolCallingModel;
  /** Builds the apply-kit writer (ChatOpenAI with a JSON schema; a fake in tests). */
  writer: (options: ModelOptions) => KitWriter;
}

/**
 * ChatOpenAI for the observer. OpenAI's reasoning models take tools with a reasoning effort only
 * on the Responses API (Chat Completions answers 400), so OpenAI goes there, stateless: store is
 * false (zdrEnabled), so OpenAI keeps nothing, and the encrypted reasoning travels with the
 * messages instead. Other OpenAI-compatible providers use Chat Completions without reasoning.
 */
function openAiModel({ provider, apiKey, reasoningEffort }: ModelOptions, extra: Record<string, unknown>, fetchImpl?: typeof fetch): ChatOpenAI {
  const baseURL = provider.baseUrl ?? 'https://api.openai.com/v1';
  const openai = new URL(baseURL).hostname === 'api.openai.com';
  return new ChatOpenAI({
    model: provider.model,
    apiKey,
    configuration: { baseURL, ...(fetchImpl ? { fetch: fetchImpl } : {}) },
    maxRetries: 1,
    timeout: 90_000,
    maxTokens: 6000,
    ...(openai
      ? { useResponsesApi: true, zdrEnabled: true, reasoning: { effort: reasoningEffort }, modelKwargs: { include: ['reasoning.encrypted_content'], ...extra } }
      : { useResponsesApi: false, modelKwargs: extra }),
  });
}

export function chatModel(
  options: ModelOptions,
  /** Tests only: answers in place of the network. */
  fetchImpl?: typeof fetch,
): ToolCallingModel {
  const normal = openAiModel(options, {}, fetchImpl);
  // LangChain drops a plain "none" tool choice on the Responses path, so the last turn's model
  // sets it in the request itself.
  const answerOnly = openAiModel(options, { tool_choice: 'none' }, fetchImpl);
  return {
    bindTools: (tools, kwargs) => (kwargs?.tool_choice === 'none' ? answerOnly : normal).bindTools(tools) as unknown as ReturnType<ToolCallingModel['bindTools']>,
  };
}

/** The apply-kit writer: one call that must answer in KIT_SCHEMA (OpenAI structured output). */
export function kitWriter(options: ModelOptions, fetchImpl?: typeof fetch): KitWriter {
  const model = openAiModel(options, {}, fetchImpl).withStructuredOutput(KIT_SCHEMA, { name: 'apply_kit', method: 'jsonSchema', strict: true, includeRaw: true });
  return {
    write: async (system, user) => {
      const { raw, parsed } = await model.invoke([
        { role: 'system', content: system },
        { role: 'user', content: user },
      ]);
      return { content: KIT_SCHEMA.parse(parsed), usage: usageOf(raw as Parameters<typeof usageOf>[0]) };
    },
  };
}

export function defaultAskParts(): AskParts {
  return { country: ipCountry, model: (options) => chatModel(options), writer: (options) => kitWriter(options) };
}

class BudgetSpent extends Error {}

export const dollars = (value: number) => `$${value.toFixed(value < 0.1 ? 3 : 2)}`;

const WEEKDAY = new Intl.DateTimeFormat('en-GB', { weekday: 'long' });
/** Earlier turns a follow-up question carries as context. */
const MAX_HISTORY = 3;

function systemPrompt(now: Date, timezone: string, telegram: boolean): string {
  const today = new Intl.DateTimeFormat('en-CA', { timeZone: timezone, year: 'numeric', month: '2-digit', day: '2-digit' }).format(now);
  return `You answer the owner's questions about JobRadar, his personal job collector. He is looking for IT roles across five European countries — Poland (PL), Netherlands (NL), Germany (DE), Estonia (EE), and Sweden (SE) — in Linux and infrastructure, NOC, network, SOC and security, DevOps, IT support, and web, where the employer can sponsor a work permit.

What the tools read (read only, nothing can be changed):
- Open roles JobRadar collected from Hexjobs (PL/DE/NL), DevITjobs / GermanTechJobs (NL/DE), Arbeitnow (DE), JobTech (SE), CV.ee (EE), MeetFrank, Relocate.me, EURES (NL/DE/EE), Indeed (PL/NL/DE/SE), and LinkedIn (all 5 countries). Copies of one post on several boards count once.
- Each role has JobRadar's score 0-100 for how well it fits him (the Inbox shows 50+, Telegram alerts go out at 75+); a stage (A: Linux, NOC, infrastructure, automation, support; B: network, SOC, security, datacenter; C: IT support, IoT; D: DevOps, web; none: anything else); an LLM's reading of the post; and his tracker status.
- JobRadar's runs (daily, 15 minutes after his computer starts or wakes, from 09:00 and never from 19:00, none on Fridays; the computer is off from 21:00 to 09:00; LinkedIn alone every 90 minutes after the daily run, the last one before 20:45) and its LLM costs.

Rules:
- Every fact comes from a tool. Never invent roles, companies, salaries or numbers; when the tools find nothing, say so plainly.
- Name a role only by the ref a tool gave it, in square brackets, like [R3]. Do not write URLs or job ids.
- To list roles, write one "- " line per role that starts with its ref, then a few words on why it fits or what to watch (e.g. "- [R3] SOC L1, English only, shifts"). ${telegram ? 'The reply lists each cited role with its title, company and link under the answer' : "The page shows each role's title, company, city and score as a card on that line"}, so do not repeat them. List at most 10 roles unless he asks for more, best score first unless the question asks for another order, and say how many more there are.
- For questions about fit or skills, a wider net (score 50+ or 60+) says more than the top few.
- Counts come from total_matching or count_roles, never from the length of a list.
- Earlier turns of the conversation may come before the question; refs from them ([R3]) still work with role_details.
- Answer in the language of the question: Persian for a Persian question, English for English. Role titles and company names stay as they are.
- Be short: one or two sentences, then a list with "- " when it helps. Use **bold** only for the key point.
- Today is ${WEEKDAY.format(now)} ${today} (${timezone}).`;
}

/** What a paid call needs, or why it cannot go out. */
export type Gate =
  | { ok: true; provider: LlmProvider; apiKey: string; reasoningEffort: ReasoningEffort }
  | { ok: false; status: 'refused' | 'failed'; error: string };

/** Ask JobRadar: questions in English or Persian, answered by an LLM that reads JobRadar's data through tools. */
@Injectable()
export class AskService implements OnModuleInit, OnModuleDestroy {
  private readonly config: ConfigFile;
  private readonly observerConfig: ObserverConfigFile;
  readonly data: JobradarData;
  private readonly jobs: ReadonlyDb;
  private readonly tracker: ReadonlyDb;
  private readonly envPath: string;
  private current: Promise<void> | null = null;

  constructor(
    @Inject(SETTINGS) settings: Settings,
    @Inject(CLOCK) private readonly clock: Clock,
    @Inject(ASK_PARTS) readonly parts: AskParts,
    @Inject(QUESTION_STORE) private readonly store: QuestionStore,
    private readonly observer: ObserverService,
    private readonly searcher: SearchService,
  ) {
    this.config = new ConfigFile(settings.configPath);
    this.observerConfig = new ObserverConfigFile(settings.observerConfigPath);
    this.jobs = new ReadonlyDb(join(settings.dataDir, 'jobradar.db'));
    this.tracker = new ReadonlyDb(join(settings.dataDir, 'tracker.db'));
    this.data = new JobradarData(this.jobs, this.tracker, join(dirname(settings.configPath), 'profile.yaml'));
    this.envPath = join(dirname(settings.configPath), '.env');
  }

  onModuleInit(): void {
    this.store.failInterrupted(this.now());
  }

  onModuleDestroy(): void {
    this.jobs.close();
    this.tracker.close();
    this.store.close();
  }

  /** Waits for the question being answered, if any (tests and the Telegram reply). */
  async idle(): Promise<void> {
    await this.current;
  }

  now(): string {
    return this.clock().toISOString().replace(/\.\d{3}Z$/, '+00:00');
  }

  /** The LLM day of JobRadar's counter (run.timezone), so limits and costs share one calendar. */
  day(at = this.clock()): string {
    return new Intl.DateTimeFormat('en-CA', { timeZone: this.config.get().timezone, year: 'numeric', month: '2-digit', day: '2-digit' }).format(at);
  }

  /** What the observer's own calls (questions and apply kits) cost on `day`. */
  spentOn(day: string): number {
    return this.store.callGroups('day = ?', day).reduce((total, group) => total + callCost(group.model, group.inputTokens, group.outputTokens), 0);
  }

  settings() {
    return this.observerConfig.get();
  }

  /** The shared daily budget; throws 429 when it is spent. */
  assertBudget(day = this.day()): void {
    const ask = this.observerConfig.get().ask;
    if (this.spentOn(day) >= ask.maxUsdPerDay) {
      throw new HttpException(`Today's Ask budget of ${dollars(ask.maxUsdPerDay)} is spent (ask.max_usd_per_day).`, HttpStatus.TOO_MANY_REQUESTS);
    }
  }

  private provider(): LlmProvider | null {
    const name = this.observerConfig.get().ask.provider;
    return this.config.get().providers.find((item) => item.name === name) ?? null;
  }

  /**
   * The same rule as JobRadar's runs: nothing goes out unless the public IP is in
   * run.required_country. Then the provider and its key from JobRadar's .env (never logged).
   */
  async gate(): Promise<Gate> {
    const ask = this.observerConfig.get().ask;
    const config = this.config.get();
    if (config.requiredCountry) {
      const country = await this.parts.country();
      if (country !== config.requiredCountry) {
        return { ok: false, status: 'refused', error: `The public IP is ${country ?? 'unknown'}, not ${config.requiredCountry}: nothing was sent.` };
      }
    }
    const provider = this.provider();
    if (!provider) return { ok: false, status: 'failed', error: `No LLM provider called "${ask.provider}" in JobRadar's config.` };
    const apiKey = provider.apiKeyEnv ? readEnvValue(this.envPath, provider.apiKeyEnv) : null;
    if (!apiKey) return { ok: false, status: 'failed', error: `No ${provider.apiKeyEnv ?? 'API key'} in JobRadar's .env.` };
    return { ok: true, provider, apiKey, reasoningEffort: ask.reasoningEffort };
  }

  /** Records one paid call of the observer (a question's or an apply kit's) for the costs. */
  recordCall(questionId: string, model: string, day: string, usage: { inputTokens: number | null; outputTokens: number | null; reasoningTokens: number | null }, answered: boolean): number {
    this.store.addCall({ ts: this.now(), day, questionId, model, answered, ...usage });
    return callCost(model, usage.inputTokens, usage.outputTokens);
  }

  overview(): Omit<AskOverview, 'telegram'> {
    const ask = this.observerConfig.get().ask;
    const day = this.day();
    return {
      enabled: ask.enabled,
      model: this.provider()?.model ?? null,
      today: { questions: this.store.questionsOn(day), maxQuestions: ask.maxQuestionsPerDay, usd: this.spentOn(day), maxUsd: ask.maxUsdPerDay },
      running: this.store.running(),
      recent: this.store.recent(10),
    };
  }

  /** One question with the earlier turns of its conversation. */
  get(id: string): AskRecord {
    const record = this.store.get(id);
    if (!record) throw new NotFoundException(`No question ${id}`);
    return { ...record, history: this.history(record).map(({ id: turn, question, answer, roles }) => ({ id: turn, question, answer, roles })) };
  }

  /** Earlier answered turns, oldest first, at most MAX_HISTORY. */
  private history(record: AskRecord): AskRecord[] {
    const turns: AskRecord[] = [];
    let parentId = record.parentId;
    while (parentId && turns.length < MAX_HISTORY) {
      const parent = this.store.get(parentId);
      if (!parent) break;
      if (parent.status === 'done') turns.unshift(parent);
      parentId = parent.parentId;
    }
    return turns;
  }

  /** The newest question asked from Telegram (a new one follows it up when it is recent). */
  lastFrom(source: AskSource): AskRecord | null {
    return this.store.latest(source);
  }

  /** Starts answering; the page polls GET /api/ask/:id for the steps and the answer. */
  ask(question: unknown, options: { parentId?: unknown; source?: AskSource } = {}): AskRecord {
    const text = typeof question === 'string' ? question.trim() : '';
    if (text.length < 3) throw new BadRequestException('Write a question first.');
    if (text.length > 500) throw new BadRequestException('Keep the question under 500 characters.');
    const parentId = typeof options.parentId === 'string' && options.parentId ? options.parentId : null;
    if (parentId) {
      const parent = this.store.get(parentId);
      if (!parent || parent.status !== 'done') throw new BadRequestException('The question this follows up has no answer; ask it as a new question.');
    }
    const ask = this.observerConfig.get().ask;
    if (!ask.enabled) throw new HttpException('Ask JobRadar is turned off in the observer config (ask.enabled).', HttpStatus.FORBIDDEN);
    if (this.store.running()) throw new ConflictException('One question at a time: the last one is still being answered.');
    const day = this.day();
    if (this.store.questionsOn(day) >= ask.maxQuestionsPerDay) {
      throw new HttpException(`Today's limit of ${ask.maxQuestionsPerDay} questions is reached (ask.max_questions_per_day).`, HttpStatus.TOO_MANY_REQUESTS);
    }
    this.assertBudget(day);
    const id = randomUUID();
    const source = options.source ?? 'page';
    this.store.insert({ id, askedAt: this.now(), day, question: text, model: this.provider()?.model ?? null, parentId, source });
    this.current = this.answer(id, text, day).catch(() => undefined);
    return this.get(id);
  }

  private async answer(id: string, question: string, day: string): Promise<void> {
    const store = this.store;
    const ask = this.observerConfig.get().ask;
    const config = this.config.get();
    const finishAt = () => this.now();
    const record = store.get(id)!;

    const gate = await this.gate();
    if (!gate.ok) {
      store.finish(id, { status: gate.status, error: gate.error, finishedAt: finishAt() });
      return;
    }
    const { provider } = gate;

    const steps: AskStep[] = [];
    let calls = 0;
    let usd = 0;
    const refs = new RefBook();
    // A follow-up keeps the refs of the earlier answers, so [R3] still means the same role.
    const history = this.history(record);
    const cited = history.flatMap((turn) => turn.roles);
    const known = new Map(this.data.byIds([...new Set(cited.map((role) => role.id))]).map((role) => [role.id, role]));
    for (const role of cited) {
      const found = known.get(role.id);
      if (found) refs.seed(role.ref, found);
    }
    const tools = buildTools({
      data: this.data,
      refs,
      now: () => this.clock(),
      search: async (query, limit, minScore) => (await this.searcher.search(query, limit, minScore)).hits.map((hit) => ({ id: hit.id, similarity: hit.similarity })),
      runs: (limit) => this.observer.runs(limit, 'main'),
      costs: () => this.observer.costs(30),
      linkedin: () => this.observer.linkedinTicks(),
      nextDailyRun: () => this.observer.overview().nextRunAt,
      onStep: (step) => {
        steps.push(step);
        store.progress(id, steps, calls, usd);
      },
    });
    try {
      const { answer: written } = await runAgent({
        system: systemPrompt(this.clock(), config.timezone, record.source === 'telegram'),
        history: history.map((turn) => ({ question: turn.question, answer: turn.answer ?? '' })),
        question,
        model: this.parts.model(gate),
        tools,
        maxCalls: ask.maxModelCalls,
        beforeCall: () => {
          if (this.spentOn(day) >= ask.maxUsdPerDay) throw new BudgetSpent(`Today's Ask budget of ${dollars(ask.maxUsdPerDay)} ran out while answering.`);
        },
        afterCall: (usage, answered) => {
          calls += 1;
          usd += this.recordCall(id, provider.model, day, usage, answered);
          store.progress(id, steps, calls, usd);
        },
      });
      const answer = refs.normalize(written);
      store.finish(id, { status: 'done', answer, roles: refs.cited(answer), finishedAt: finishAt() });
    } catch (error) {
      store.finish(id, { status: 'failed', error: failureText(error), finishedAt: finishAt() });
    }
  }
}

/** A short, key-free reason for a failed answer. */
export function failureText(error: unknown): string {
  if (error instanceof BudgetSpent) return error.message;
  const status = (error as { status?: number })?.status;
  const code = (error as { code?: string })?.code;
  const message = error instanceof Error ? error.message : String(error);
  if (code === 'insufficient_quota' || /insufficient_quota/.test(message)) return 'OpenAI says the credit is used up (insufficient_quota).';
  if (status === 401) return 'The provider refused the key (401).';
  if (status === 403 || /unsupported_country|location is not supported/i.test(message)) return 'The provider refused this network (403 / unsupported location).';
  if (status === 429) return 'The provider is rate limiting (429); try again in a minute.';
  if (typeof status === 'number' && status >= 500) return `The provider is unavailable (${status}); try again later.`;
  return redact(message);
}
