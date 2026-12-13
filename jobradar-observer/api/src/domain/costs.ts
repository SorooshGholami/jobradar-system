import { CREDIT_USD, ESTIMATE_PER_CALL, PAID_SINCE, callCost, isPaid } from './prices';
import type { CostDay, Costs, ProviderUsage } from './types';

/** llm_calls grouped by day and model. */
export interface CallGroup {
  day: string;
  provider: string;
  model: string;
  calls: number;
  answered: number;
  inputTokens: number;
  outputTokens: number;
  reasoningTokens: number;
}

export function providerUsage(groups: CallGroup[]): ProviderUsage[] {
  const merged = new Map<string, ProviderUsage>();
  for (const group of groups) {
    const key = `${group.provider}|${group.model}`;
    const item = merged.get(key) ?? {
      provider: group.provider,
      model: group.model,
      calls: 0,
      answered: 0,
      inputTokens: 0,
      outputTokens: 0,
      reasoningTokens: 0,
      usd: 0,
      paid: isPaid(group.model),
    };
    item.calls += group.calls;
    item.answered += group.answered;
    item.inputTokens += group.inputTokens;
    item.outputTokens += group.outputTokens;
    item.reasoningTokens += group.reasoningTokens;
    item.usd += callCost(group.model, group.inputTokens, group.outputTokens);
    merged.set(key, item);
  }
  return [...merged.values()].sort((a, b) => b.calls - a.calls);
}

/**
 * Cost per day: exact from the stored tokens; calls counted in llm_usage but with no token row
 * (before JobRadar 1.12.0) are estimated at ESTIMATE_PER_CALL, or 0 before the paid model.
 */
export function costDay(day: string, calls: number, groups: CallGroup[]): CostDay {
  const own = groups.filter((group) => group.day === day);
  const counted = own.reduce((total, group) => total + group.calls, 0);
  const exactUsd = own.reduce((total, group) => total + callCost(group.model, group.inputTokens, group.outputTokens), 0);
  const missing = Math.max(0, calls - counted);
  const estimated = day >= PAID_SINCE ? missing * ESTIMATE_PER_CALL : 0;
  return {
    day,
    calls: Math.max(calls, counted),
    exact: missing === 0,
    usd: exactUsd + estimated,
    estimatedUsd: estimated,
    inputTokens: own.reduce((total, group) => total + group.inputTokens, 0),
    outputTokens: own.reduce((total, group) => total + group.outputTokens, 0),
  };
}

/** The OpenAI billing figure at one moment, with the exact cost of that day's later calls. */
export interface Checkpoint {
  creditUsd: number;
  usedUsd: number;
  checkedAt: string;
  /** The checkpoint's day, in JobRadar's LLM-day time zone. */
  day: string;
  sameDayAfterUsd: number;
}

const groupsUsd = (groups: CallGroup[]) => groups.reduce((total, group) => total + callCost(group.model, group.inputTokens, group.outputTokens), 0);

/** A day's JobRadar cost plus the observer's own Ask calls of that day (always exact). */
function dayWithAsk(item: CostDay, askGroups: CallGroup[]): CostDay {
  const own = askGroups.filter((group) => group.day === item.day);
  if (own.length === 0) return item;
  return {
    ...item,
    calls: item.calls + own.reduce((total, group) => total + group.calls, 0),
    usd: item.usd + groupsUsd(own),
    inputTokens: item.inputTokens + own.reduce((total, group) => total + group.inputTokens, 0),
    outputTokens: item.outputTokens + own.reduce((total, group) => total + group.outputTokens, 0),
  };
}

export function buildCosts(input: {
  usage: { day: string; calls: number }[];
  groups: CallGroup[];
  /** Ask JobRadar's calls, grouped like llm_calls (provider "ask"). */
  askGroups?: CallGroup[];
  today: string;
  cap: number;
  days: number;
  checkpoint?: Checkpoint | null;
}): Costs {
  const { usage, groups, today } = input;
  const askGroups = input.askGroups ?? [];
  const calls = new Map(usage.map((row) => [row.day, row.calls]));
  for (const group of [...groups, ...askGroups]) if (!calls.has(group.day)) calls.set(group.day, 0);
  const allDays = [...calls.keys()].sort();
  // llm_usage counts JobRadar's calls only, so the estimate for days without tokens stays JobRadar's.
  const every = allDays.map((day) => dayWithAsk(costDay(day, calls.get(day) ?? 0, groups), askGroups));

  const shown: CostDay[] = [];
  const end = new Date(`${today}T12:00:00Z`);
  for (let back = input.days - 1; back >= 0; back -= 1) {
    const day = new Date(end.getTime() - back * 86_400_000).toISOString().slice(0, 10);
    shown.push(every.find((item) => item.day === day) ?? { day, calls: 0, exact: true, usd: 0, estimatedUsd: 0, inputTokens: 0, outputTokens: 0 });
  }

  const month = today.slice(0, 7);
  const add = (items: CostDay[], pick: (item: CostDay) => number) => items.reduce((total, item) => total + pick(item), 0);
  const inMonth = every.filter((item) => item.day.startsWith(month));
  const paidDays = every.filter((item) => item.day >= PAID_SINCE);
  let monthUsd = add(inMonth, (item) => item.usd);
  let monthEstimated = add(inMonth, (item) => item.estimatedUsd);
  let usedUsd = add(paidDays, (item) => item.usd);
  // Pace: the last 7 full days before today (paid days only), days without calls counted as $0.
  const weekStart = new Date(end.getTime() - 7 * 86_400_000).toISOString().slice(0, 10);
  const firstPaced = weekStart > PAID_SINCE ? weekStart : PAID_SINCE;
  const pacedDays = Math.round((end.getTime() - new Date(`${firstPaced}T12:00:00Z`).getTime()) / 86_400_000);
  const perDayUsd = pacedDays > 0 ? add(every.filter((item) => item.day >= firstPaced && item.day < today), (item) => item.usd) / pacedDays : null;
  let credit: Costs['credit'] = {
    boughtUsd: CREDIT_USD,
    usedUsd,
    leftUsd: CREDIT_USD - usedUsd,
    since: PAID_SINCE,
    checkedAt: null,
    reportedUsd: null,
    sinceCheckUsd: 0,
    perDayUsd: null,
    daysLeft: null,
  };
  const checkpoint = input.checkpoint;
  if (checkpoint) {
    // OpenAI's own figure replaces everything up to its moment; later calls are added on top.
    const later = every.filter((item) => item.day > checkpoint.day);
    usedUsd = checkpoint.usedUsd + checkpoint.sameDayAfterUsd + add(later, (item) => item.usd);
    credit = {
      boughtUsd: checkpoint.creditUsd,
      usedUsd,
      leftUsd: checkpoint.creditUsd - usedUsd,
      since: PAID_SINCE,
      checkedAt: checkpoint.checkedAt,
      reportedUsd: checkpoint.usedUsd,
      sinceCheckUsd: usedUsd - checkpoint.usedUsd,
      perDayUsd: null,
      daysLeft: null,
    };
    if (checkpoint.day.startsWith(month)) {
      monthUsd = usedUsd - add(paidDays.filter((item) => item.day < `${month}-01`), (item) => item.usd);
      monthEstimated = add(later.filter((item) => item.day.startsWith(month)), (item) => item.estimatedUsd);
    }
  }
  credit.perDayUsd = perDayUsd;
  credit.daysLeft = perDayUsd && perDayUsd > 0 ? Math.max(0, credit.leftUsd) / perDayUsd : null;
  const dayOfMonth = Number(today.slice(8, 10));
  const daysInMonth = new Date(Date.UTC(Number(today.slice(0, 4)), Number(today.slice(5, 7)), 0)).getUTCDate();
  // Spend per day since paying, projected over the month (the first paid month starts mid-month).
  const firstDay = month === PAID_SINCE.slice(0, 7) ? Number(PAID_SINCE.slice(8, 10)) : 1;
  const activeDays = Math.max(1, dayOfMonth - firstDay + 1);
  const projectedUsd = monthUsd + (monthUsd / activeDays) * (daysInMonth - dayOfMonth);

  const jobradarProviders = providerUsage(groups);
  const answered = jobradarProviders.reduce((total, item) => total + item.answered, 0);
  const exactUsd = jobradarProviders.reduce((total, item) => total + item.usd, 0);
  const todayItem = every.find((item) => item.day === today);
  return {
    days: shown,
    providers: providerUsage([...groups, ...askGroups]),
    // today.calls is JobRadar's own counter, measured against its daily cap.
    today: { day: today, calls: calls.get(today) ?? 0, cap: input.cap, usd: todayItem?.usd ?? 0 },
    month: { usd: monthUsd, estimatedPart: monthEstimated, projectedUsd },
    credit,
    perJobUsd: answered ? exactUsd / answered : null,
    exactSince: groups.length ? groups.map((group) => group.day).sort()[0] : null,
    ask: {
      calls: askGroups.reduce((total, group) => total + group.calls, 0),
      usd: groupsUsd(askGroups),
      todayUsd: groupsUsd(askGroups.filter((group) => group.day === today)),
    },
  };
}
