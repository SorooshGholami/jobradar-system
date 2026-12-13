/** Turns text into vectors on this computer (no API, no cost). */
export interface Embedder {
  /** e5 models expect "query: " for what is searched and "passage: " for what is searched in. */
  embed(texts: string[], kind: 'query' | 'passage'): Promise<number[][]>;
  readonly dimensions: number;
}

/**
 * multilingual-e5-small (int8, 118 MB, 384 dimensions; English and Polish posts), run with
 * transformers.js on the CPU from ~/.local/share/jobradar-observer/models. It never downloads:
 * the files were fetched once and their checksum checked on 2026-10-17.
 */
export class LocalEmbedder implements Embedder {
  readonly dimensions = 384;
  private pipe: Promise<(input: string[], options: object) => Promise<{ tolist(): number[][] }>> | null = null;

  constructor(
    private readonly modelDir: string,
    private readonly model = 'Xenova/multilingual-e5-small',
  ) {}

  private load() {
    if (!this.pipe) {
      this.pipe = (async () => {
        const transformers = await import('@huggingface/transformers');
        transformers.env.localModelPath = this.modelDir.endsWith('/') ? this.modelDir : `${this.modelDir}/`;
        transformers.env.allowRemoteModels = false;
        const extractor = await transformers.pipeline('feature-extraction', this.model, { dtype: 'q8' });
        return extractor as unknown as (input: string[], options: object) => Promise<{ tolist(): number[][] }>;
      })();
      this.pipe.catch(() => {
        this.pipe = null; // try again on the next call
      });
    }
    return this.pipe;
  }

  async embed(texts: string[], kind: 'query' | 'passage'): Promise<number[][]> {
    if (texts.length === 0) return [];
    const extractor = await this.load();
    const output = await extractor(texts.map((text) => `${kind}: ${text}`), { pooling: 'mean', normalize: true });
    return output.tolist();
  }
}
