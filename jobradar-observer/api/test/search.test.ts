import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';

import { afterAll, beforeAll, describe, expect, it } from 'vitest';

import type { Embedder } from '../src/search/embedder';
import { plan, sync, toDoc } from '../src/search/indexer';
import { SearchService } from '../src/search/search.service';
import { pointId, type VectorHit, type VectorPoint, type VectorStore } from '../src/search/vector-store';
import type { Settings } from '../src/settings';

/** Vectors from a few keywords: enough to tell network, Java and support roles apart. */
const WORDS = ['network', 'noc', 'linux', 'java', 'spring', 'support', 'helpdesk', 'sieci'];
class FakeEmbedder implements Embedder {
  readonly dimensions = WORDS.length;
  calls = 0;
  async embed(texts: string[]): Promise<number[][]> {
    this.calls += texts.length;
    return texts.map((text) => {
      const lower = text.toLowerCase();
      const vector = WORDS.map((word) => (lower.includes(word) ? 1 : 0));
      if (lower.includes('sieci')) vector[0] = 1; // Polish "network"
      const length = Math.hypot(...vector) || 1;
      return vector.map((value) => value / length);
    });
  }
}

class FakeStore implements VectorStore {
  points = new Map<string, VectorPoint>();
  async ensure(): Promise<void> {}
  async upsert(points: VectorPoint[]): Promise<void> {
    for (const point of points) this.points.set(point.id, point);
  }
  async remove(ids: string[]): Promise<void> {
    for (const id of ids) this.points.delete(id);
  }
  async search(vector: number[], limit: number): Promise<VectorHit[]> {
    return [...this.points.values()]
      .map((point) => ({ id: point.id, payload: point.payload, score: point.vector.reduce((sum, value, index) => sum + value * vector[index], 0) }))
      .sort((a, b) => b.score - a.score)
      .slice(0, limit);
  }
  async vector(id: string): Promise<number[] | null> {
    return this.points.get(id)?.vector ?? null;
  }
  async count(): Promise<number> {
    return this.points.size;
  }
}

const id = (n: number) => `${n}`.padStart(40, 'a');

describe('index plan', () => {
  it('embeds new and changed roles and drops deleted ones', () => {
    const docs = [toDoc({ id: id(1), title: 'NOC Engineer', company: 'Acme', city: 'Kraków', description: 'network', description_sha: 's1' }),
      toDoc({ id: id(2), title: 'Java Developer', company: 'Beta', city: null, description: null, description_sha: null })];
    const state = { [id(1)]: docs[0].hash, [id(2)]: 'old', [id(3)]: 'gone' };
    const work = plan(docs, state);
    expect(work.embed.map((doc) => doc.jobId)).toEqual([id(2)]);
    expect(work.remove).toEqual([id(3)]);
    expect(docs[0].text.startsWith('NOC Engineer · Acme · Kraków. network')).toBe(true);
    expect(pointId(id(1))).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/);
  });

  it('syncs in batches and saves the state after each', async () => {
    const docs = Array.from({ length: 5 }, (_, n) => toDoc({ id: id(n), title: `Linux admin ${n}`, company: null, city: null, description: null, description_sha: null }));
    const saves: number[] = [];
    const store = new FakeStore();
    const state = await sync(docs, {}, new FakeEmbedder(), store, (s) => saves.push(Object.keys(s).length), () => {}, 2);
    expect(Object.keys(state)).toHaveLength(5);
    expect(saves).toEqual([2, 4, 5]);
    expect(store.points.size).toBe(5);
  });
});

describe('search service on a JobRadar database', () => {
  let dir: string;
  let service: SearchService;
  const embedder = new FakeEmbedder();
  const store = new FakeStore();

  beforeAll(async () => {
    dir = mkdtempSync(join(tmpdir(), 'observer-search-'));
    const db = new DatabaseSync(join(dir, 'jobradar.db'));
    db.exec(`
      CREATE TABLE jobs (id TEXT PRIMARY KEY, source TEXT, url TEXT, title TEXT, company TEXT, city TEXT, description TEXT,
        description_sha TEXT, first_seen_at TEXT, canonical_id TEXT);
      CREATE TABLE analysis (job_id TEXT PRIMARY KEY, score INTEGER, stage TEXT);
      INSERT INTO jobs VALUES ('${id(1)}', 'hexjobs', 'https://example.test/1', 'NOC Engineer', 'Acme', 'Kraków', 'network monitoring linux', 's1', '2026-10-17', NULL);
      INSERT INTO jobs VALUES ('${id(2)}', 'hexjobs', 'https://example.test/2', 'Administrator sieci', 'Beta', 'Warszawa', 'sieci linux', 's2', '2026-10-17', NULL);
      INSERT INTO jobs VALUES ('${id(3)}', 'indeed', 'https://example.test/3', 'Java Developer', 'Gamma', 'Kraków', 'java spring', 's3', '2026-10-17', NULL);
      INSERT INTO jobs VALUES ('${id(4)}', 'linkedin', 'https://example.test/4', 'IT Support', 'Delta', 'Łódź', 'helpdesk support', 's4', '2026-10-17', NULL);
      INSERT INTO jobs VALUES ('${id(5)}', 'indeed', 'https://example.test/5', 'NOC Engineer', 'Acme', 'Kraków', 'network', 's5', '2026-10-17', '${id(1)}');
      INSERT INTO analysis VALUES ('${id(1)}', 82, 'A'), ('${id(2)}', 64, 'B'), ('${id(3)}', 30, 'none'), ('${id(4)}', 45, 'C');
    `);
    db.close();
    const tracker = new DatabaseSync(join(dir, 'tracker.db'));
    tracker.exec(`CREATE TABLE applications (job_id TEXT PRIMARY KEY, status TEXT NOT NULL); INSERT INTO applications VALUES ('${id(2)}', 'applied');`);
    tracker.close();
    const settings = { dataDir: dir } as Settings;
    service = new SearchService(settings, { embedder, store, statePath: join(dir, 'state', 'index.json'), everyMs: 0 });
    await service.syncNow();
  });

  afterAll(() => {
    service.onModuleDestroy();
    rmSync(dir, { recursive: true, force: true });
  });

  it('indexes canonical roles only', () => {
    expect(service.getStatus()).toMatchObject({ ready: true, indexed: 4, roles: 4, lastError: null });
    expect(store.points.size).toBe(4); // the copy (job 5) is not indexed
  });

  it('finds roles by meaning, in either language, with current scores', async () => {
    const result = await service.search('network monitoring job', 10);
    expect(result.hits.slice(0, 2).map((hit) => hit.title).sort()).toEqual(['Administrator sieci', 'NOC Engineer']);
    expect(result.hits.find((hit) => hit.id === id(2))).toMatchObject({ applied: true, score: 64, stage: 'B' });
    const good = await service.search('network monitoring job', 10, 70);
    expect(good.hits.map((hit) => hit.id)).toEqual([id(1)]);
  });

  it('lists similar roles without the role itself', async () => {
    const result = await service.similar(id(1), 3);
    expect(result.similarTo).toEqual({ id: id(1), title: 'NOC Engineer' });
    expect(result.hits[0].id).toBe(id(2));
    expect(result.hits.some((hit) => hit.id === id(1))).toBe(false);
  });

  it('does not embed again what did not change, and rebuilds when Qdrant lost its data', async () => {
    const before = embedder.calls;
    await service.syncNow();
    expect(embedder.calls).toBe(before);
    store.points.clear();
    await service.syncNow();
    expect(store.points.size).toBe(4);
  });
});
