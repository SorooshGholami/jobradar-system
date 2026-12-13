import { useState } from 'react';

import type { CostDay, Costs } from '../api';
import { count, tokens, usd, when } from '../format';

const W = 640;
const H = 200;
const PAD = { top: 12, right: 8, bottom: 26, left: 44 };

function niceMax(value: number): number {
  if (value <= 0) return 0.1;
  const step = 10 ** Math.floor(Math.log10(value));
  return Math.ceil(value / step) * step;
}

function dayLabel(day: string): string {
  return new Date(`${day}T12:00:00Z`).toLocaleDateString('en-GB', { day: 'numeric', month: 'short' });
}

/** Dollars per day; estimated days (before token logging) are hatched. One series, one hue. */
function DailyChart({ days, onHover }: { days: CostDay[]; onHover: (day: CostDay | null) => void }) {
  const max = niceMax(Math.max(...days.map((day) => day.usd)));
  const plotW = W - PAD.left - PAD.right;
  const plotH = H - PAD.top - PAD.bottom;
  const slot = plotW / days.length;
  const barW = Math.max(3, slot - 2);
  const y = (value: number) => PAD.top + plotH - (value / max) * plotH;
  const ticks = [0, max / 2, max];
  return (
    <svg className="chart" viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`LLM cost per day for the last ${days.length} days`} onMouseLeave={() => onHover(null)}>
      <defs>
        <pattern id="hatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
          <rect width="6" height="6" fill="rgba(138,143,255,0.28)" />
          <line x1="0" y1="0" x2="0" y2="6" stroke="#8a8fff" strokeWidth="2" />
        </pattern>
      </defs>
      {ticks.map((tick) => (
        <g key={tick}>
          <line className="grid" x1={PAD.left} x2={W - PAD.right} y1={y(tick)} y2={y(tick)} />
          <text className="axis" x={PAD.left - 6} y={y(tick)} textAnchor="end" dominantBaseline="central">
            {usd(tick, tick === 0 ? 0 : max < 1 ? 2 : 1)}
          </text>
        </g>
      ))}
      {days.map((day, index) => {
        const x = PAD.left + index * slot + (slot - barW) / 2;
        const top = y(day.usd);
        const height = Math.max(0, PAD.top + plotH - top);
        const r = Math.min(4, barW / 2, height);
        return (
          <g key={day.day} onMouseEnter={() => onHover(day)} onFocus={() => onHover(day)} tabIndex={0} aria-label={`${dayLabel(day.day)}: ${usd(day.usd)}, ${day.calls} calls${day.exact ? '' : ', estimated'}`}>
            <rect x={PAD.left + index * slot} y={PAD.top} width={slot} height={plotH} fill="transparent" />
            {height > 0 && (
              <path
                className={`bar${day.exact ? '' : ' est'}`}
                d={`M ${x} ${top + height} V ${top + r} Q ${x} ${top} ${x + r} ${top} H ${x + barW - r} Q ${x + barW} ${top} ${x + barW} ${top + r} V ${top + height} Z`}
              />
            )}
          </g>
        );
      })}
      {days.map((day, index) =>
        index % Math.ceil(days.length / 6) === 0 || index === days.length - 1 ? (
          <text key={`l-${day.day}`} className="axis" x={PAD.left + index * slot + slot / 2} y={H - 8} textAnchor="middle">
            {index === days.length - 1 ? 'today' : dayLabel(day.day)}
          </text>
        ) : null,
      )}
    </svg>
  );
}

export function CostsPanel({ costs }: { costs: Costs }) {
  const [hover, setHover] = useState<CostDay | null>(null);
  const [asTable, setAsTable] = useState(false);
  const shown = hover ?? costs.days[costs.days.length - 1];
  return (
    <section className="costs glass" aria-label="LLM costs">
      <div className="costs-head">
        <h2>LLM costs</h2>
        <span className="small">30-day token usage from JobRadar&apos;s LLM log</span>
        <button type="button" className="btn ghost" style={{ marginInlineStart: 'auto' }} onClick={() => setAsTable((value) => !value)}>
          {asTable ? 'Show chart' : 'Show as table'}
        </button>
      </div>
      <div className="kpis">
        <div className="kpi glass">
          <span className="label">This month</span>
          <span className="value key num">{usd(costs.month.usd, 2)}</span>
          <span className="sub">on track for about {usd(costs.month.projectedUsd, 2)}</span>
        </div>
        <div className="kpi glass">
          <span className="label">Credit left</span>
          <span className="value num">{usd(costs.credit.leftUsd, 2)}</span>
          {costs.credit.daysLeft !== null && costs.credit.perDayUsd !== null && (
            <span className={`sub${costs.credit.daysLeft < 7 ? ' warn' : ''}`}>
              about {Math.floor(costs.credit.daysLeft)} days at {usd(costs.credit.perDayUsd, 2)} a day (last 7 days)
            </span>
          )}
          <span className="sub">
            {costs.credit.reportedUsd !== null && costs.credit.checkedAt
              ? `of ${usd(costs.credit.boughtUsd, 2)}: OpenAI showed ${usd(costs.credit.reportedUsd, 2)} used ${when(costs.credit.checkedAt)}, ${usd(costs.credit.sinceCheckUsd, 3)} since`
              : `of ${usd(costs.credit.boughtUsd, 2)} bought ${dayLabel(costs.credit.since)}, ${usd(costs.credit.usedUsd, 2)} used (estimated)`}
          </span>
        </div>
        <div className="kpi glass">
          <span className="label">Per job</span>
          <span className="value num">{costs.perJobUsd !== null ? usd(costs.perJobUsd, 5) : '≈ $0.0008'}</span>
          <span className="sub">{costs.perJobUsd !== null ? 'average of the stored calls' : 'exact from the next run on'}</span>
        </div>
      </div>
      <div className="costs-grid">
        <div>
          {asTable ? (
            <table className="qtable">
              <thead>
                <tr>
                  <th>Day</th>
                  <th style={{ textAlign: 'end' }}>Calls</th>
                  <th style={{ textAlign: 'end' }}>Cost</th>
                  <th>How</th>
                </tr>
              </thead>
              <tbody>
                {[...costs.days].reverse().filter((day) => day.calls > 0).map((day) => (
                  <tr key={day.day}>
                    <td>{dayLabel(day.day)}</td>
                    <td className="n">{count(day.calls)}</td>
                    <td className="n">{usd(day.usd)}</td>
                    <td>{day.exact ? 'exact' : 'estimated'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <>
              <DailyChart days={costs.days} onHover={setHover} />
              <div className="chart-tip" aria-live="polite">
                {shown && (
                  <>
                    <b>{dayLabel(shown.day)}</b> · {usd(shown.usd)} · {count(shown.calls)} calls
                    {shown.inputTokens ? ` · ${tokens(shown.inputTokens)} in / ${tokens(shown.outputTokens)} out` : ''}
                    {shown.exact ? '' : ' · estimated'}
                  </>
                )}
              </div>
            </>
          )}
        </div>
        <div>
          <h3 className="label section-title">By model, exact calls</h3>
          {costs.providers.length ? (
            <table className="qtable">
              <thead>
                <tr>
                  <th>Model</th>
                  <th style={{ textAlign: 'end' }}>Calls</th>
                  <th style={{ textAlign: 'end' }}>Tokens</th>
                  <th style={{ textAlign: 'end' }}>Cost</th>
                </tr>
              </thead>
              <tbody>
                {costs.providers.map((item) => (
                  <tr key={`${item.provider}-${item.model}`}>
                    <td>{item.provider === 'ask' ? `${item.model} · Ask and apply kits` : item.model}</td>
                    <td className="n">{count(item.calls)}</td>
                    <td className="n">{tokens(item.inputTokens + item.outputTokens)}</td>
                    <td className="n">{item.paid ? usd(item.usd) : 'free'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <p className="note">No exact model calls stored in the last 30 days.</p>
          )}
        </div>
      </div>
    </section>
  );
}
