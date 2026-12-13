import { describe, expect, it } from 'vitest';

import { initialKitTarget, panelHref } from './panel';

describe('links to JobRadar panel', () => {
  it('opens the Inbox, or one role by its id', () => {
    expect(panelHref('http://127.0.0.1:8765')).toBe('http://127.0.0.1:8765/');
    expect(panelHref('http://127.0.0.1:8765', 'a1b2')).toBe('http://127.0.0.1:8765/?job=a1b2');
    expect(panelHref('http://127.0.0.1:8765', 'x&y=1 #z')).toBe('http://127.0.0.1:8765/?job=x%26y%3D1%20%23z');
  });

  it('parses /?kit=<id>&title=<title> deep links for Apply kit', () => {
    expect(initialKitTarget('')).toBeNull();
    expect(initialKitTarget('?kit=')).toBeNull();
    expect(initialKitTarget('?kit=job-1')).toEqual({ id: 'job-1', title: 'Apply kit' });
    expect(initialKitTarget('?kit=job%2F1&title=Linux%20Admin')).toEqual({ id: 'job/1', title: 'Linux Admin' });
  });
});
