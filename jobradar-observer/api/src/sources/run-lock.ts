import { readFileSync } from 'node:fs';

/**
 * True while a `jobradar run` holds run.lock. The lock file keeps the pid of the last run, so
 * the process itself is checked: a killed run leaves a stale pid behind.
 */
export function runIsAlive(lockPath: string): boolean {
  let pid: number;
  try {
    pid = Number(readFileSync(lockPath, 'utf8').trim());
  } catch {
    return false;
  }
  if (!Number.isInteger(pid) || pid <= 0) return false;
  try {
    return readFileSync(`/proc/${pid}/cmdline`, 'utf8').includes('jobradar');
  } catch {
    return false;
  }
}
