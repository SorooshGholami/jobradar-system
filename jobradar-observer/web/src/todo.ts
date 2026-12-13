import type { FollowUp } from './api';

/** Follow-ups shown before "Show all": the best ones (the list comes best score first). */
export const FIRST_FOLLOW_UPS = 5;

export const followUpKey = (item: Pick<FollowUp, 'id' | 'stage'>) => `${item.id}:${item.stage}`;

/** What the list shows: the first few (or all), without the ones just marked done. */
export function visibleFollowUps(items: FollowUp[], hidden: ReadonlySet<string>, expanded: boolean) {
  const open = items.filter((item) => !hidden.has(followUpKey(item)));
  const shown = expanded ? open : open.slice(0, FIRST_FOLLOW_UPS);
  return { shown, rest: open.length - shown.length };
}

export function followUpLine(item: FollowUp): string {
  return [
    item.score !== null ? `score ${item.score}` : null,
    item.company,
    item.stage === 0 ? `next step: ${item.nextAction ?? 'due'}` : `applied ${item.days} days ago, no answer marked yet`,
  ]
    .filter(Boolean)
    .join(' · ');
}
