import type { Costs, Overview } from '../api';
import { count, duration, runTone, trigger, usd, when } from '../format';
import { StatusPill } from './StageNodeView';

/** At a glance: the last daily run, new good roles today, the Inbox, and today's LLM spend. */
export function Summary({ overview, costs }: { overview: Overview; costs: Costs | null }) {
  const run = overview.lastRun;
  const llm = overview.llmToday;
  const used = llm.cap ? Math.min(1, llm.calls / llm.cap) : 0;
  return (
    <section className="kpis" aria-label="Summary">
      <div className="kpi glass">
        <span className="label">Last run</span>
        {run ? (
          <>
            <span className="value" style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
              {when(run.startedAt).replace('today ', '')}
              <StatusPill status={runTone(run.status)} text={run.status} />
            </span>
            <span className={`sub${run.reason ? ' warn' : ''}`}>
              {run.reason || `${trigger(run.trigger)}, ${count(run.newJobs)} new${run.durationMs ? `, ${duration(run.durationMs)}` : ''}`}
            </span>
          </>
        ) : (
          <span className="sub">No runs yet</span>
        )}
      </div>
      <div className="kpi glass">
        <span className="label">New today at {overview.inbox.minScore}+</span>
        <span className="value key num">{count(overview.inbox.newToday)}</span>
        <span className="sub">roles found since midnight, not applied</span>
      </div>
      <div className="kpi glass">
        <span className="label">Inbox at {overview.inbox.minScore}+</span>
        <span className="value num">{count(overview.inbox.atMin)}</span>
        <span className="sub">
          {count(overview.inbox.atNotify)} at {overview.inbox.notifyScore}+, {count(overview.inbox.applied)} applied
        </span>
      </div>
      <div className="kpi glass">
        <span className="label">LLM today</span>
        <span className="value num">{usd(llm.usd)}</span>
        <span className="sub">
          {count(llm.calls)} of {count(llm.cap)} calls{costs ? ` · ${usd(costs.month.usd, 2)} this month` : ''}
        </span>
        <div className={`meter${used >= 1 ? ' full' : ''}`} role="meter" aria-valuemin={0} aria-valuemax={llm.cap} aria-valuenow={llm.calls} aria-label="LLM calls used today">
          <span style={{ width: `${used * 100}%` }} />
        </div>
      </div>
    </section>
  );
}
