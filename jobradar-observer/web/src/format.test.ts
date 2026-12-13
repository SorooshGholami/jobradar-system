import { describe, expect, it } from 'vitest';

import { dailyLine, when } from './format';

const NOW = new Date(2026, 9, 19, 11, 0);
const at = (day: number, hour: number, minute = 0) => new Date(2026, 9, day, hour, minute).toISOString();
const daily = (state: 'waiting' | 'running' | 'done' | 'day_off' | 'closed', nextStart: string | null) => ({
  cameUp: at(19, 9, 40), readyAt: at(19, 9, 55), state, startedAt: null, nextStart, startupDelayMinutes: 15, writtenAt: at(19, 11),
});

describe('the daily run line (JobRadar 1.16.0: 15 minutes after the computer is up)', () => {
  it('names the day', () => {
    expect(when(at(19, 9, 55), NOW)).toBe('today 09:55');
    expect(when(at(20, 9), NOW)).toBe('tomorrow 09:00');
    expect(when(at(18, 9), NOW)).toBe('yesterday 09:00');
  });

  it('says when the run starts, or that only its earliest start is known', () => {
    expect(dailyLine({ daily: daily('waiting', at(19, 11, 15)), nextRunAt: at(19, 11, 15) }, NOW)).toBe('Next daily run today 11:15');
    expect(dailyLine({ daily: daily('running', null), nextRunAt: at(20, 9) }, NOW)).toBe('Daily run in progress');
    expect(dailyLine({ daily: daily('done', null), nextRunAt: at(20, 9) }, NOW)).toBe(
      "Today's daily run done · next from tomorrow 09:00, 15 min after start-up",
    );
    expect(dailyLine({ daily: daily('day_off', at(20, 9)), nextRunAt: at(20, 9) }, NOW)).toBe(
      'Day off · next daily run from tomorrow 09:00, 15 min after start-up',
    );
    expect(dailyLine({ daily: null, nextRunAt: at(20, 9) }, NOW)).toBe('Next daily run tomorrow 09:00');
  });
});
