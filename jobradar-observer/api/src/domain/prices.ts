/**
 * LLM prices in US dollars per million tokens, as JobRadar's HANDOFF recorded them
 * (official price lists read on 2026-10-11). Reasoning tokens are billed as output tokens.
 * Gemini runs on the free tier for this account, so it costs nothing.
 */
export const PRICES: Record<string, { input: number; output: number }> = {
  'gpt-6-luna': { input: 0.1, output: 0.5 },
};

/** Days before JobRadar stored tokens (v1.12.0) are estimated from the call count. */
export const ESTIMATE_PER_CALL = 0.0008;
/** gpt-6-luna became the main model on this day; before it every call went to free Gemini. */
export const PAID_SINCE = '2026-10-11';
/** Prepaid OpenAI credit bought on PAID_SINCE. */
export const CREDIT_USD = 5;

export function callCost(model: string, inputTokens: number | null, outputTokens: number | null): number {
  const price = PRICES[model];
  if (!price) return 0;
  return ((inputTokens ?? 0) * price.input + (outputTokens ?? 0) * price.output) / 1_000_000;
}

export function isPaid(model: string): boolean {
  return model in PRICES;
}
