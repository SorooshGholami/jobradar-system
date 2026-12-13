import { useCallback, useEffect, useRef, useState } from 'react';

export type * from '../../api/src/domain/types';
import type { Overview } from '../../api/src/domain/types';

export async function getJson<T>(path: string): Promise<T> {
  const response = await fetch(path, { headers: { Accept: 'application/json' } });
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as { message?: string } | null;
    throw new Error(body?.message ?? `${response.status} ${response.statusText}`);
  }
  return (await response.json()) as T;
}

export async function postJson<T>(path: string, body: unknown): Promise<T> {
  const response = await fetch(path, {
    method: 'POST',
    headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    const answer = (await response.json().catch(() => null)) as { message?: string } | null;
    throw new Error(answer?.message ?? `${response.status} ${response.statusText}`);
  }
  return (await response.json()) as T;
}

export async function deleteJson<T>(path: string): Promise<T> {
  const response = await fetch(path, { method: 'DELETE', headers: { Accept: 'application/json' } });
  if (!response.ok) {
    const answer = (await response.json().catch(() => null)) as { message?: string } | null;
    throw new Error(answer?.message ?? `${response.status} ${response.statusText}`);
  }
  return (await response.json()) as T;
}

export interface Loaded<T> {
  data: T | null;
  error: string | null;
  reload: () => void;
}

/** Fetches `path` now, again every `everyMs`, and whenever `path` or `bump` changes. */
export function usePolled<T>(path: string, everyMs: number, bump = 0): Loaded<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const current = useRef(path);

  useEffect(() => {
    current.current = path;
    let cancelled = false;
    getJson<T>(path)
      .then((value) => {
        if (!cancelled && current.current === path) {
          setData(value);
          setError(null);
        }
      })
      .catch((reason: Error) => !cancelled && setError(reason.message));
    return () => {
      cancelled = true;
    };
  }, [path, tick, bump]);

  useEffect(() => {
    const timer = window.setInterval(() => setTick((value) => value + 1), everyMs);
    return () => window.clearInterval(timer);
  }, [everyMs]);

  const reload = useCallback(() => setTick((value) => value + 1), []);
  return { data, error, reload };
}

/** The run in progress from the server's event stream (null when none; undefined until known). */
export function useLiveRun(): Overview['active'] | undefined {
  const [active, setActive] = useState<Overview['active'] | undefined>(undefined);
  useEffect(() => {
    const source = new EventSource('/api/live');
    source.onmessage = (message) => setActive(JSON.parse(message.data) as Overview['active']);
    return () => source.close();
  }, []);
  return active;
}
