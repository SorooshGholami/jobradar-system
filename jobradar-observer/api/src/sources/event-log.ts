import { readFileSync, statSync } from 'node:fs';

import type { LogEvent } from '../domain/types';

/** JSON event lines from JobRadar's run log (scheduler.log). Other lines (JobSpy errors) are skipped. */
export function parseEvents(text: string): LogEvent[] {
  const events: LogEvent[] = [];
  for (const line of text.split('\n')) {
    if (!line.startsWith('{')) continue;
    try {
      const record = JSON.parse(line) as LogEvent;
      if (typeof record.ts === 'string' && typeof record.event === 'string') events.push(record);
    } catch {
      // a line cut by a killed run
    }
  }
  return events;
}

export class EventLog {
  private cache: { key: string; events: LogEvent[] } | null = null;

  constructor(private readonly path: string) {}

  events(): LogEvent[] {
    let key: string;
    try {
      const info = statSync(this.path);
      key = `${info.size}:${info.mtimeMs}`;
    } catch {
      return [];
    }
    if (this.cache?.key !== key) {
      this.cache = { key, events: parseEvents(readFileSync(this.path, 'utf8')) };
    }
    return this.cache.events;
  }
}
