import { BadRequestException, ConflictException, HttpException, HttpStatus, Inject, Injectable, NotFoundException } from '@nestjs/common';

import { AskService, failureText } from '../ask/ask.service';
import { QUESTION_STORE, QuestionStore } from '../ask/question-store';
import type { ApplyKit, Digest, Reminders } from '../domain/types';
import { CLOCK, ObserverService, type Clock } from '../observer.service';
import { FOLLOW_UP_DAYS, buildDigest, buildReminders } from './digest';
import { KIT_SYSTEM, kitPrompt } from './kit';

/** Characters of the post the kit's model reads (the Ask tools read 2,500). */
const KIT_POST_CHARS = 6000;

/** Help with applying: the weekly digest, the reminders (both free) and apply kits (paid, like Ask). */
@Injectable()
export class ApplyService {
  private writing: string | null = null;

  constructor(
    @Inject(CLOCK) private readonly clock: Clock,
    @Inject(QUESTION_STORE) private readonly store: QuestionStore,
    private readonly asker: AskService,
    private readonly observer: ObserverService,
  ) {}

  private notifyScore(): number {
    return this.observer.overview().inbox.notifyScore;
  }

  reminders(): Reminders {
    return buildReminders({
      roles: this.asker.data.roles(),
      applications: this.asker.data.applications(),
      now: this.clock(),
      minScore: this.notifyScore(),
      done: this.store.doneFollowUps(),
    });
  }

  /** He followed one up (or takes that back): kept in the observer's own database. */
  setFollowUpDone(jobId: string, stage: unknown, done: boolean): { ok: true } {
    const value = Number(stage);
    if (!Number.isInteger(value) || !(value === 0 || FOLLOW_UP_DAYS.includes(value))) {
      throw new BadRequestException(`stage must be 0, ${FOLLOW_UP_DAYS.join(' or ')}.`);
    }
    if (!/^[\w.:-]{1,200}$/.test(jobId)) throw new BadRequestException('Not a job id.');
    if (done) this.store.markFollowUpDone(jobId, value, this.clock().toISOString());
    else this.store.unmarkFollowUpDone(jobId, value);
    return { ok: true };
  }

  digest(days = 7): Digest {
    const now = this.clock();
    // JobRadar's format (+00:00), so the comparison with started_at is exact.
    const since = new Date(now.getTime() - days * 86_400_000).toISOString().replace(/\.\d{3}Z$/, '+00:00');
    return buildDigest({
      roles: this.asker.data.roles(),
      applications: this.asker.data.applications(),
      runs: this.observer.runs(60, 'main'),
      ticks: this.observer.ticksSince(since),
      costs: this.observer.costs(Math.max(days, 7)),
      now,
      days,
      minScore: this.notifyScore(),
      done: this.store.doneFollowUps(),
    });
  }

  kitIds(): string[] {
    return this.store.kitIds();
  }

  /** The stored kit of a role, or null when none was made yet. */
  kit(jobId: string): ApplyKit | null {
    const stored = this.store.kit(jobId);
    if (!stored) return null;
    const role = this.asker.data.byIds([jobId])[0];
    return {
      jobId,
      title: role?.title ?? 'A role no longer in JobRadar',
      company: role?.company ?? null,
      url: role?.url ?? '',
      score: role?.score ?? null,
      createdAt: stored.createdAt,
      model: stored.model,
      usd: stored.usd,
      content: stored.content,
    };
  }

  /** Writes a kit with one model call (about $0.001–0.005); the same limits and IP rule as Ask. */
  async makeKit(jobId: string): Promise<ApplyKit> {
    const settings = this.asker.settings().ask;
    if (!settings.enabled) throw new HttpException('Ask JobRadar (and its apply kits) is turned off in the observer config (ask.enabled).', HttpStatus.FORBIDDEN);
    if (this.writing) throw new ConflictException('One apply kit at a time: the last one is still being written.');
    const role = this.asker.data.details(jobId, KIT_POST_CHARS);
    if (!role) throw new NotFoundException(`No role ${jobId} in JobRadar.`);
    const profile = this.asker.data.profile();
    if (!profile) throw new HttpException("JobRadar's profile.yaml is missing, so a kit cannot be written.", HttpStatus.FAILED_DEPENDENCY);
    const day = this.asker.day();
    this.asker.assertBudget(day);
    this.writing = jobId;
    try {
      const gate = await this.asker.gate();
      if (!gate.ok) throw new HttpException(gate.error, gate.status === 'refused' ? HttpStatus.FORBIDDEN : HttpStatus.FAILED_DEPENDENCY);
      let content;
      let usage;
      try {
        ({ content, usage } = await this.asker.parts.writer(gate).write(KIT_SYSTEM, kitPrompt(profile, role)));
      } catch (error) {
        this.asker.recordCall(`kit:${jobId}`, gate.provider.model, day, { inputTokens: null, outputTokens: null, reasoningTokens: null }, false);
        throw new HttpException(failureText(error), HttpStatus.BAD_GATEWAY);
      }
      const usd = this.asker.recordCall(`kit:${jobId}`, gate.provider.model, day, usage, true);
      this.store.saveKit({ jobId, createdAt: this.asker.now(), day, model: gate.provider.model, usd, content });
      return this.kit(jobId)!;
    } finally {
      this.writing = null;
    }
  }
}
