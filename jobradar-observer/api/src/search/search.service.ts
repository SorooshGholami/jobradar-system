import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';

import { Inject, Injectable, NotFoundException, type OnModuleDestroy, type OnModuleInit } from '@nestjs/common';

import type { SearchHit, SearchResult, SearchStatus } from '../domain/types';
import { SETTINGS, type Settings } from '../settings';
import { ReadonlyDb } from '../sources/readonly-db';
import { LocalEmbedder, type Embedder } from './embedder';
import { sync, toDoc, type IndexState, type JobText } from './indexer';
import { pointId, QdrantStore, type VectorStore } from './vector-store';

export const SEARCH_PARTS = Symbol('SEARCH_PARTS');
export interface SearchParts {
  embedder: Embedder;
  store: VectorStore;
  /** Where the index state lives (the observer's own data, never JobRadar's). */
  statePath: string;
  /** 0 = no timer (tests run sync by hand). */
  everyMs: number;
  /** False when Qdrant / semantic search is turned off (OBSERVER_QDRANT=""). */
  enabled?: boolean;
}

export function defaultSearchParts(settings: Settings): SearchParts {
  const enabled = Boolean(settings.qdrantUrl.trim());
  return {
    embedder: new LocalEmbedder(settings.modelDir),
    store: new QdrantStore(settings.qdrantUrl),
    statePath: join(settings.observerDataDir, 'search-index.json'),
    everyMs: enabled ? 10 * 60_000 : 0,
    enabled,
  };
}

const TRACKED = ['applied', 'interview', 'offer', 'rejected'];

interface JobRow extends JobText {
  source: string;
  url: string;
  first_seen_at: string;
  score: number | null;
  stage: string | null;
}

/** Search JobRadar's roles by meaning. Reads jobradar.db / tracker.db read only. */
@Injectable()
export class SearchService implements OnModuleInit, OnModuleDestroy {
  private readonly jobs: ReadonlyDb;
  private readonly tracker: ReadonlyDb;
  private readonly disabled: boolean;
  private timer: NodeJS.Timeout | null = null;
  private state: IndexState = {};
  private status: SearchStatus = { ready: false, indexed: 0, roles: 0, running: false, progress: null, lastSync: null, lastError: null };

  constructor(
    @Inject(SETTINGS) settings: Settings,
    @Inject(SEARCH_PARTS) private readonly parts: SearchParts,
  ) {
    this.jobs = new ReadonlyDb(join(settings.dataDir, 'jobradar.db'));
    this.tracker = new ReadonlyDb(join(settings.dataDir, 'tracker.db'));
    this.disabled = parts.enabled === false;
    if (this.disabled) {
      this.status.lastError = 'Semantic search is disabled';
    } else {
      this.state = this.loadState();
    }
  }

  onModuleInit(): void {
    if (this.parts.everyMs <= 0) return;
    setTimeout(() => void this.syncNow(), 5_000).unref();
    this.timer = setInterval(() => void this.syncNow(), this.parts.everyMs);
    this.timer.unref();
  }

  onModuleDestroy(): void {
    if (this.timer) clearInterval(this.timer);
    this.jobs.close();
    this.tracker.close();
  }

  private loadState(): IndexState {
    try {
      return existsSync(this.parts.statePath) ? (JSON.parse(readFileSync(this.parts.statePath, 'utf8')) as IndexState) : {};
    } catch {
      return {};
    }
  }

  private saveState(state: IndexState): void {
    mkdirSync(dirname(this.parts.statePath), { recursive: true });
    const temporary = `${this.parts.statePath}.tmp`;
    writeFileSync(temporary, JSON.stringify(state));
    renameSync(temporary, this.parts.statePath);
  }

  private roles(ids?: string[]): JobRow[] {
    const filter = ids ? `AND j.id IN (${ids.map(() => '?').join(', ')})` : '';
    return this.jobs.all<JobRow>(
      `SELECT j.id, j.title, j.company, j.city, j.description, j.description_sha, j.source, j.url, j.first_seen_at,
              a.score, a.stage
       FROM jobs j LEFT JOIN analysis a ON a.job_id = j.id
       WHERE j.canonical_id IS NULL ${filter}`,
      ...(ids ?? []),
    );
  }

  private tracked(): Set<string> {
    try {
      const marks = TRACKED.map(() => '?').join(', ');
      return new Set(this.tracker.all<{ job_id: string }>(`SELECT job_id FROM applications WHERE status IN (${marks})`, ...TRACKED).map((row) => row.job_id));
    } catch {
      return new Set();
    }
  }

  private hidden(): Set<string> {
    try {
      return new Set(this.tracker.all<{ job_id: string }>("SELECT job_id FROM applications WHERE status = 'hidden'").map((row) => row.job_id));
    } catch {
      return new Set();
    }
  }

  /** Index new and changed roles, drop deleted ones. One at a time; a failure is retried next round. */
  async syncNow(): Promise<SearchStatus> {
    if (this.disabled || this.status.running) return this.getStatus();
    this.status = { ...this.status, running: true, lastError: null };
    try {
      const docs = this.roles().map(toDoc);
      // Qdrant's data gone (or never there) while the state says indexed: start over.
      const stored = await this.parts.store.count().catch(() => 0);
      if (stored === 0 && Object.keys(this.state).length > 0) this.state = {};
      this.state = await sync(docs, this.state, this.parts.embedder, this.parts.store, (state) => this.saveState(state), (progress) => {
        this.status = { ...this.status, progress, indexed: Object.keys(this.state).length };
      });
      this.status = { ...this.status, ready: true, indexed: Object.keys(this.state).length, roles: docs.length, progress: null, lastSync: new Date().toISOString() };
    } catch (error) {
      this.status = { ...this.status, progress: null, lastError: error instanceof Error ? error.message : String(error) };
    } finally {
      this.status = { ...this.status, running: false };
    }
    return this.status;
  }

  getStatus(): SearchStatus {
    return { ...this.status, indexed: Object.keys(this.state).length };
  }

  private hits(found: { id: string; score: number; payload: Record<string, unknown> }[], minScore: number, limit: number, skip?: string): SearchHit[] {
    const ids = found.map((hit) => String(hit.payload.job_id ?? '')).filter((id) => id && id !== skip);
    if (ids.length === 0) return [];
    const rows = new Map(this.roles(ids).map((row) => [row.id, row]));
    const tracked = this.tracked();
    const hidden = this.hidden();
    const out: SearchHit[] = [];
    for (const hit of found) {
      const row = rows.get(String(hit.payload.job_id ?? ''));
      if (!row || row.id === skip || hidden.has(row.id)) continue; // deleted, dismissed, or now a copy since the last sync
      if ((row.score ?? 0) < minScore) continue;
      out.push({
        id: row.id,
        title: row.title,
        company: row.company,
        city: row.city,
        source: row.source,
        url: row.url,
        score: row.score,
        stage: row.stage,
        similarity: Math.round(hit.score * 1000) / 1000,
        applied: tracked.has(row.id),
        firstSeenAt: row.first_seen_at,
      });
      if (out.length >= limit) break;
    }
    return out;
  }

  async search(query: string, limit = 20, minScore = 0): Promise<SearchResult> {
    const text = query.trim().slice(0, 500);
    if (!text || this.disabled) return { query: text, similarTo: null, hits: [], status: this.getStatus() };
    const [vector] = await this.parts.embedder.embed([text], 'query');
    const found = await this.parts.store.search(vector, Math.min(200, limit * 4));
    return { query: text, similarTo: null, hits: this.hits(found, minScore, limit), status: this.getStatus() };
  }

  async similar(jobId: string, limit = 10, minScore = 0): Promise<SearchResult> {
    const [row] = this.roles([jobId]);
    if (!row) throw new NotFoundException(`No role ${jobId}`);
    if (this.disabled) return { query: '', similarTo: { id: row.id, title: row.title }, hits: [], status: this.getStatus() };
    let vector = await this.parts.store.vector(pointId(jobId)).catch(() => null);
    if (!vector) [vector] = await this.parts.embedder.embed([toDoc(row).text], 'passage');
    const found = await this.parts.store.search(vector, Math.min(200, (limit + 1) * 4));
    return { query: '', similarTo: { id: row.id, title: row.title }, hits: this.hits(found, minScore, limit, jobId), status: this.getStatus() };
  }
}
