import { createHash } from 'node:crypto';

/** The vector store the search uses (Qdrant over its REST API; tests pass a fake). */
export interface VectorPoint {
  id: string;
  vector: number[];
  payload: Record<string, unknown>;
}

export interface VectorHit {
  id: string;
  score: number;
  payload: Record<string, unknown>;
}

export interface VectorStore {
  ensure(size: number): Promise<void>;
  upsert(points: VectorPoint[]): Promise<void>;
  remove(ids: string[]): Promise<void>;
  search(vector: number[], limit: number): Promise<VectorHit[]>;
  vector(id: string): Promise<number[] | null>;
  count(): Promise<number>;
}

/** A JobRadar job id as a Qdrant point id, which must be a UUID: the id's SHA-1, cut to 128 bits. */
export function pointId(jobId: string): string {
  const hex = createHash('sha1').update(jobId).digest('hex').slice(0, 32);
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20, 32)}`;
}

/** Qdrant on 127.0.0.1:6333, one collection of cosine vectors. */
export class QdrantStore implements VectorStore {
  constructor(
    private readonly base: string,
    private readonly collection = 'jobradar_jobs',
  ) {}

  private async call<T>(method: string, path: string, body?: unknown): Promise<T> {
    const response = await fetch(`${this.base}/collections/${this.collection}${path}`, {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(30_000),
    });
    if (!response.ok) throw new Error(`Qdrant ${method} ${path}: ${response.status} ${(await response.text()).slice(0, 200)}`);
    return ((await response.json()) as { result: T }).result;
  }

  async ensure(size: number): Promise<void> {
    const exists = await fetch(`${this.base}/collections/${this.collection}/exists`, { signal: AbortSignal.timeout(10_000) });
    if (!exists.ok) throw new Error(`Qdrant is not answering (${exists.status})`);
    const { result } = (await exists.json()) as { result: { exists: boolean } };
    if (!result.exists) await this.call('PUT', '', { vectors: { size, distance: 'Cosine' } });
  }

  async upsert(points: VectorPoint[]): Promise<void> {
    if (points.length) await this.call('PUT', '/points?wait=true', { points });
  }

  async remove(ids: string[]): Promise<void> {
    if (ids.length) await this.call('POST', '/points/delete?wait=true', { points: ids });
  }

  async search(vector: number[], limit: number): Promise<VectorHit[]> {
    const result = await this.call<{ points: VectorHit[] }>('POST', '/points/query', { query: vector, limit, with_payload: true });
    return result.points.map((point) => ({ id: String(point.id), score: point.score, payload: point.payload ?? {} }));
  }

  async vector(id: string): Promise<number[] | null> {
    const points = await this.call<{ id: string; vector?: number[] }[]>('POST', '/points', { ids: [id], with_vector: true, with_payload: false });
    return points[0]?.vector ?? null;
  }

  async count(): Promise<number> {
    return (await this.call<{ count: number }>('POST', '/points/count', { exact: true })).count;
  }
}
