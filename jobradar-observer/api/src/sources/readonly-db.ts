import { existsSync } from 'node:fs';
import { DatabaseSync, type SQLInputValue } from 'node:sqlite';

export type Row = Record<string, unknown>;

/**
 * A SQLite database opened read only (SQLITE_OPEN_READONLY). JobRadar writes in WAL mode, so
 * every statement sees the last committed state, even while a run is writing.
 */
export class ReadonlyDb {
  private db: DatabaseSync | null = null;
  private readonly tables = new Map<string, boolean>();

  constructor(private readonly path: string) {}

  private open(): DatabaseSync {
    if (!this.db) {
      if (!existsSync(this.path)) throw new Error(`Database not found: ${this.path}`);
      this.db = new DatabaseSync(this.path, { readOnly: true });
      this.tables.clear();
    }
    return this.db;
  }

  all<T = Row>(sql: string, ...params: SQLInputValue[]): T[] {
    return this.run(() => this.open().prepare(sql).all(...params) as T[]);
  }

  get<T = Row>(sql: string, ...params: SQLInputValue[]): T | undefined {
    return this.run(() => this.open().prepare(sql).get(...params) as T | undefined);
  }

  hasTable(name: string): boolean {
    const known = this.tables.get(name);
    if (known) return true; // a table never disappears; a missing one may be created by JobRadar later
    const found = this.get("SELECT 1 AS found FROM sqlite_master WHERE type = 'table' AND name = ?", name) !== undefined;
    this.tables.set(name, found);
    return found;
  }

  close(): void {
    this.db?.close();
    this.db = null;
  }

  /** One retry on a fresh connection: JobRadar's VACUUM or a restored backup replaces the file. */
  private run<T>(query: () => T): T {
    try {
      return query();
    } catch (error) {
      this.close();
      return query();
    }
  }
}
