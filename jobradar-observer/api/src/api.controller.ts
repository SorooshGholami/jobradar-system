import { Body, Controller, Delete, ForbiddenException, Get, Headers, HttpCode, Param, Post, Query, Sse, type MessageEvent } from '@nestjs/common';
import { Observable, distinctUntilChanged, interval, map, startWith } from 'rxjs';

import { ApplyService } from './apply/apply.service';
import { AskService } from './ask/ask.service';
import { TelegramService } from './ask/telegram.service';
import type { ApplyKit, AskOverview, AskRecord, Costs, Digest, Overview, Pipeline, Reminders, RunSummary, SearchResult, SearchStatus } from './domain/types';
import { ObserverService } from './observer.service';
import { SearchService } from './search/search.service';

const LIVE_POLL_MS = 2000;

function clamp(value: string | undefined, fallback: number, max: number): number {
  const parsed = Number(value);
  return Number.isInteger(parsed) && parsed > 0 ? Math.min(parsed, max) : fallback;
}

/** The observer's page (8770) and Vite's dev server (5173), by IP or by name. */
const LOCAL_HOST = /^(127\.0\.0\.1|localhost|\[::1\]):(8770|5173)$/;

/**
 * A question costs money, so only this computer's own page may ask: the Host must be local (no
 * DNS rebinding) and an Origin, when sent, must be the page itself (no other site posting here).
 */
export function assertLocalPage(host: string | undefined, origin: string | undefined): void {
  if (!host || !LOCAL_HOST.test(host)) throw new ForbiddenException('Ask only from the observer page on this computer.');
  if (origin !== undefined) {
    let originHost: string;
    try {
      originHost = new URL(origin).host;
    } catch {
      throw new ForbiddenException('Ask only from the observer page on this computer.');
    }
    if (!LOCAL_HOST.test(originHost)) throw new ForbiddenException('Ask only from the observer page on this computer.');
  }
}

@Controller()
export class ApiController {
  constructor(
    private readonly observer: ObserverService,
    private readonly searcher: SearchService,
    private readonly asker: AskService,
    private readonly apply: ApplyService,
    private readonly telegram: TelegramService,
  ) {}

  /** Ask JobRadar: today's use and limits, the question being answered, the last ten, Telegram. */
  @Get('ask')
  askOverview(): AskOverview {
    return { ...this.asker.overview(), telegram: this.telegram.status() };
  }

  /** Starts an answer (JSON body {question, parentId?}); poll GET ask/:id for its steps and the answer. */
  @Post('ask')
  @HttpCode(202)
  ask(@Body() body: { question?: unknown; parentId?: unknown } | undefined, @Headers('host') host?: string, @Headers('origin') origin?: string): AskRecord {
    assertLocalPage(host, origin);
    return this.asker.ask(body?.question, { parentId: body?.parentId, source: 'page' });
  }

  /** Follow-ups due and good roles closing soon: n8n's daily reminder reads this. Free. */
  @Get('reminders')
  reminders(): Reminders {
    return this.apply.reminders();
  }

  /** He followed it up: it leaves To do and the daily reminder (JSON body {stage}; 0, 7 or 14). */
  @Post('followups/:id/done')
  @HttpCode(200)
  followUpDone(@Param('id') id: string, @Body() body: { stage?: unknown } | undefined, @Headers('host') host?: string, @Headers('origin') origin?: string): { ok: true } {
    assertLocalPage(host, origin);
    return this.apply.setFollowUpDone(id, body?.stage, true);
  }

  /** Undo of the above (?stage=7). */
  @Delete('followups/:id/done')
  followUpUndo(@Param('id') id: string, @Query('stage') stage?: string, @Headers('host') host?: string, @Headers('origin') origin?: string): { ok: true } {
    assertLocalPage(host, origin);
    return this.apply.setFollowUpDone(id, stage, false);
  }

  /** The week in numbers and the best new roles: n8n's weekly digest reads this. Free. */
  @Get('digest')
  digest(@Query('days') days?: string): Digest {
    return this.apply.digest(clamp(days, 7, 31));
  }

  /** Job ids that already have an apply kit. */
  @Get('kits')
  kits(): string[] {
    return this.apply.kitIds();
  }

  @Get('jobs/:id/kit')
  kit(@Param('id') id: string): { kit: ApplyKit | null } {
    return { kit: this.apply.kit(id) };
  }

  /** Writes (or rewrites) a role's apply kit: one paid model call, the same limits as Ask. */
  @Post('jobs/:id/kit')
  makeKit(@Param('id') id: string, @Headers('host') host?: string, @Headers('origin') origin?: string): Promise<ApplyKit> {
    assertLocalPage(host, origin);
    return this.apply.makeKit(id);
  }

  @Get('ask/:id')
  askRecord(@Param('id') id: string): AskRecord {
    return this.asker.get(id);
  }

  @Get('health')
  health(): { ok: true } {
    return { ok: true };
  }

  @Get('overview')
  overview(): Overview {
    return this.observer.overview();
  }

  /** kind: main (default: daily, catch-up, Run now, retries), ticks (LinkedIn ticks) or all. */
  @Get('runs')
  runs(@Query('limit') limit?: string, @Query('kind') kind?: string): RunSummary[] {
    const which = kind === 'ticks' || kind === 'all' ? kind : 'main';
    return this.observer.runs(clamp(limit, 30, 200), which);
  }

  /** `latest` is the newest daily run (not a LinkedIn tick), finished or not. */
  @Get('runs/:id/pipeline')
  pipeline(@Param('id') id: string): Pipeline {
    return this.observer.pipeline(id);
  }

  @Get('costs')
  costs(@Query('days') days?: string): Costs {
    return this.observer.costs(clamp(days, 30, 366));
  }

  /** Roles by meaning: q in English or Polish; min is JobRadar's score (0-100). */
  @Get('search')
  search(@Query('q') q?: string, @Query('limit') limit?: string, @Query('min') min?: string): Promise<SearchResult> {
    return this.searcher.search(q ?? '', clamp(limit, 20, 100), Number(min) > 0 ? Math.min(Number(min), 100) : 0);
  }

  @Get('search/status')
  searchStatus(): SearchStatus {
    return this.searcher.getStatus();
  }

  @Get('jobs/:id/similar')
  similar(@Param('id') id: string, @Query('limit') limit?: string, @Query('min') min?: string): Promise<SearchResult> {
    return this.searcher.similar(id, clamp(limit, 10, 50), Number(min) > 0 ? Math.min(Number(min), 100) : 0);
  }

  /** Server-sent events: the run in progress (or null), sent again whenever it changes. */
  @Sse('live')
  live(): Observable<MessageEvent> {
    return interval(LIVE_POLL_MS).pipe(
      startWith(0),
      map(() => JSON.stringify(this.observer.live())),
      distinctUntilChanged(),
      map((data) => ({ data })),
    );
  }
}
