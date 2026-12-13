import { createHash } from 'node:crypto';

import type { Embedder } from './embedder';
import { pointId, type VectorStore } from './vector-store';

/** One canonical JobRadar role as the search sees it. */
export interface SearchDoc {
  jobId: string;
  text: string;
  hash: string;
}

export interface JobText {
  id: string;
  title: string;
  company: string | null;
  city: string | null;
  description: string | null;
  description_sha: string | null;
}

/** What is embedded: title, company and city, then the start of the post (e5 reads 512 tokens). */
export const DESCRIPTION_CHARS = 1500;

export function toDoc(job: JobText): SearchDoc {
  const description = (job.description ?? '').replace(/\s+/g, ' ').trim().slice(0, DESCRIPTION_CHARS);
  const text = [job.title, job.company, job.city].filter(Boolean).join(' · ') + (description ? `. ${description}` : '');
  const hash = createHash('sha1').update(`${job.title}|${job.company ?? ''}|${job.city ?? ''}|${job.description_sha ?? description}`).digest('hex');
  return { jobId: job.id, text, hash };
}

/** Indexed job id -> hash of the text it was embedded from (kept by the observer, not JobRadar). */
export type IndexState = Record<string, string>;

export function plan(docs: SearchDoc[], state: IndexState): { embed: SearchDoc[]; remove: string[] } {
  const wanted = new Set(docs.map((doc) => doc.jobId));
  return {
    embed: docs.filter((doc) => state[doc.jobId] !== doc.hash),
    remove: Object.keys(state).filter((jobId) => !wanted.has(jobId)),
  };
}

export interface SyncProgress {
  done: number;
  total: number;
}

/**
 * Brings the vector store in line with the roles: embeds new and changed ones in batches, removes
 * roles JobRadar deleted. Returns the new state; it is saved after every batch through `save`,
 * so an interrupted sync goes on where it stopped.
 */
export async function sync(
  docs: SearchDoc[],
  state: IndexState,
  embedder: Embedder,
  store: VectorStore,
  save: (state: IndexState) => void,
  onProgress: (progress: SyncProgress) => void = () => {},
  batch = 16,
): Promise<IndexState> {
  await store.ensure(embedder.dimensions);
  const work = plan(docs, state);
  const next: IndexState = { ...state };
  if (work.remove.length) {
    await store.remove(work.remove.map(pointId));
    for (const jobId of work.remove) delete next[jobId];
    save(next);
  }
  onProgress({ done: 0, total: work.embed.length });
  for (let start = 0; start < work.embed.length; start += batch) {
    const slice = work.embed.slice(start, start + batch);
    const vectors = await embedder.embed(slice.map((doc) => doc.text), 'passage');
    await store.upsert(slice.map((doc, index) => ({ id: pointId(doc.jobId), vector: vectors[index], payload: { job_id: doc.jobId } })));
    for (const doc of slice) next[doc.jobId] = doc.hash;
    save(next);
    onProgress({ done: Math.min(start + batch, work.embed.length), total: work.embed.length });
  }
  return next;
}
