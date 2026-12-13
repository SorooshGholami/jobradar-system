import { describe, expect, it } from 'vitest';

import type { FollowUp } from './api';
import { FIRST_FOLLOW_UPS, followUpKey, followUpLine, visibleFollowUps } from './todo';

const item = (id: string, extra: Partial<FollowUp> = {}): FollowUp => ({
  id, title: `Role ${id}`, company: 'Acme', url: null, appliedAt: '2026-10-21', days: 12, stage: 7, nextAction: null, score: 80, ...extra,
});

describe('To do follow-ups', () => {
  const items = Array.from({ length: 8 }, (_, i) => item(`r${i}`));

  it('shows the first few and counts the rest', () => {
    const view = visibleFollowUps(items, new Set(), false);
    expect(view.shown.map((x) => x.id)).toEqual(items.slice(0, FIRST_FOLLOW_UPS).map((x) => x.id));
    expect(view.rest).toBe(8 - FIRST_FOLLOW_UPS);
  });

  it('shows all when opened', () => {
    const view = visibleFollowUps(items, new Set(), true);
    expect(view.shown).toHaveLength(8);
    expect(view.rest).toBe(0);
  });

  it('hides one marked done at once, before the list reloads', () => {
    const view = visibleFollowUps(items, new Set([followUpKey(items[0])]), false);
    expect(view.shown[0].id).toBe('r1');
    expect(view.rest).toBe(8 - 1 - FIRST_FOLLOW_UPS);
  });

  it('says why in one line', () => {
    expect(followUpLine(item('a'))).toBe('score 80 · Acme · applied 12 days ago, no answer marked yet');
    expect(followUpLine(item('b', { stage: 0, nextAction: 'call back', company: null, score: null }))).toBe('next step: call back');
  });
});
