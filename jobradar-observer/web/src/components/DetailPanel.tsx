import { ExternalLink } from 'lucide-react';
import type { ReactNode } from 'react';

import type { StageDetail, StageNode } from '../api';
import { clock, count, duration, tokens, trigger, usd, when } from '../format';
import { PanelLink } from '../panel';
import { STAGE_ICONS, StatusPill } from './StageNodeView';

const SPAN_COLORS: Record<string, string> = {
  hexjobs: 'var(--indigo)',
  devitjobs: '#60a5fa',
  arbeitnow: '#a78bfa',
  jobtech: '#38bdf8',
  cvee: '#34d399',
  meetfrank: '#f472b6',
  relocateme: '#2dd4bf',
  eures: '#fb923c',
  iranestekhdam: '#10b981',
  eestekhdam: '#06b6d4',
  indeed: 'var(--mint)',
  linkedin: 'var(--pink)',
  analysis: 'var(--ink-muted)',
};
const SPAN_NAMES: Record<string, string> = {
  hexjobs: 'Hexjobs',
  devitjobs: 'DevITjobs',
  arbeitnow: 'Arbeitnow',
  jobtech: 'JobTech',
  cvee: 'CV.ee',
  meetfrank: 'MeetFrank',
  relocateme: 'Relocate.me',
  eures: 'EURES',
  iranestekhdam: 'IranEstekhdam',
  eestekhdam: 'E-Estekhdam',
  indeed: 'Indeed',
  linkedin: 'LinkedIn',
  analysis: 'Scoring and LLM',
};
const QUERY_TONE: Record<string, string> = { ok: 'ok', blocked: 'warn', skipped: 'idle', error: 'error' };
const ANALYSIS_NAMES: Record<string, string> = {
  llm: 'analysed by the LLM (new or kept)',
  skipped: 'skipped by the rules (no LLM)',
  rules_only: 'waiting for the LLM (budget or time)',
  llm_failed: 'LLM call failed',
};

function Fact({ value, label }: { value: ReactNode; label: string }) {
  return (
    <div className="fact">
      <b>{value}</b>
      <span>{label}</span>
    </div>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div>
      <h3 className="label section-title">{title}</h3>
      {children}
    </div>
  );
}

type RoleAction = (role: { id: string; title: string }) => void;

function Body({ detail, onKit }: { detail: StageDetail; onKit: RoleAction }) {
  switch (detail.kind) {
    case 'schedule': {
      const shown = detail.spans.filter((span) => span.stage !== 'pracuj' && (span.ms ?? 0) > 0);
      const total = shown.reduce((sum, span) => sum + (span.ms ?? 0), 0);
      return (
        <>
          <div className="facts">
            <Fact value={when(detail.startedAt)} label={`started by ${trigger(detail.trigger).toLowerCase()}`} />
            <Fact value={detail.finishedAt ? duration(detail.durationMs) : 'running'} label={detail.finishedAt ? `finished ${clock(detail.finishedAt)}` : 'not finished yet'} />
          </div>
          {shown.length > 0 && (
            <Section title="Where the time went">
              <div className="spans" role="img" aria-label={shown.map((span) => `${SPAN_NAMES[span.stage] ?? span.stage} ${duration(span.ms)}`).join(', ')}>
                {shown.map((span) => (
                  <div key={span.stage} style={{ flex: span.ms ?? 0, background: SPAN_COLORS[span.stage] ?? 'var(--ink-muted)' }}>
                    {(span.ms ?? 0) / total > 0.14 ? duration(span.ms) : ''}
                  </div>
                ))}
              </div>
              <div className="span-key">
                {shown.map((span) => (
                  <span key={span.stage}>
                    <i style={{ background: SPAN_COLORS[span.stage] ?? 'var(--ink-muted)' }} />
                    {SPAN_NAMES[span.stage] ?? span.stage} {duration(span.ms)}
                  </span>
                ))}
              </div>
            </Section>
          )}
          {detail.retries.length > 0 && (
            <Section title="LinkedIn retries after it">
              <ul className="events">
                {detail.retries.map((retry) => (
                  <li key={retry.id}>
                    <time>{clock(retry.startedAt)}</time>
                    <span className={`dot tone-${retry.status === 'ok' ? 'ok' : retry.status === 'running' ? 'running' : 'warn'}`} />
                    <span>
                      {retry.status}, {count(retry.newJobs)} new{retry.reason ? ` · ${retry.reason}` : ''}
                    </span>
                  </li>
                ))}
              </ul>
            </Section>
          )}
          <Section title="Events">
            {detail.events.length ? (
              <ul className="events">
                {detail.events.map((event, index) => (
                  <li key={`${event.ts}-${index}`}>
                    <time>{clock(event.ts)}</time>
                    <span className={`dot tone-${event.tone}`} />
                    <span>{event.label}</span>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="note">This run wrote no events to the run log (runs from the command line print them to the terminal).</p>
            )}
          </Section>
        </>
      );
    }
    case 'ip':
      return detail.checks.length ? (
        <>
          <p className="note">The public IP left the US during the run, so JobRadar sent nothing more after that point.</p>
          <ul className="events">
            {detail.checks.map((check, index) => (
              <li key={index}>
                <time>{clock(check.ts)}</time>
                <span className="dot tone-error" />
                <span>{check.label}</span>
              </li>
            ))}
          </ul>
          {detail.skippedSources.length > 0 && <p className="note">Not run: {detail.skippedSources.join(', ')}.</p>}
        </>
      ) : (
        <p className="note">Every check said US: at the start, before each source and before the LLM.</p>
      );
    case 'source': {
      if (detail.notInRun) return <p className="note">This run did not collect from this source (a LinkedIn retry runs LinkedIn alone).</p>;
      if (detail.queries.length === 0 && !detail.ticks) return <p className="note">Collecting now: its searches show up here when the source is done.</p>;
      if (detail.ticks) {
        return (
          <>
            <p className="note">
              LinkedIn runs on its own: one search every 90 minutes around the clock (not 09:00–11:00, not on Fridays), a 6-hour pause
              after a 429 and 24 hours after three in a row. These are its latest ticks.
            </p>
            <table className="qtable">
              <thead>
                <tr>
                  <th>When</th>
                  <th>Search</th>
                  <th>Status</th>
                  <th style={{ textAlign: 'end' }}>New</th>
                </tr>
              </thead>
              <tbody>
                {detail.ticks.map((tick) => (
                  <tr key={tick.id} className={tick.new === 0 && !tick.blocked ? 'zero' : ''}>
                    <td className="n" style={{ textAlign: 'start' }}>{when(tick.startedAt)}</td>
                    <td>{tick.query && tick.query !== '*' ? tick.query : '—'}</td>
                    <td>
                      <span className={`tone-${tick.blocked ? 'warn' : tick.status === 'ok' ? 'ok' : 'idle'}`}>{tick.blocked ? '429' : tick.status}</span>
                    </td>
                    <td className="n">{count(tick.new)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </>
        );
      }
      const ok = detail.queries.filter((query) => query.status === 'ok').length;
      const fetched = detail.queries.reduce((sum, query) => sum + query.fetched, 0);
      const fresh = detail.queries.reduce((sum, query) => sum + query.new, 0);
      return (
        <>
          <div className="facts">
            <Fact value={`${ok} / ${detail.queries.length}`} label="searches done" />
            <Fact value={count(fresh)} label={`new of ${count(fetched)} seen`} />
            {detail.durationMs !== null && <Fact value={duration(detail.durationMs)} label="time" />}
            {detail.forgotten > 0 && <Fact value={count(detail.forgotten)} label="reposts of removed roles dropped" />}
            {detail.waits > 0 && <Fact value={detail.waits} label="10-minute waits after a 429" />}
            {detail.deferred !== null && <Fact value={count(detail.deferred)} label={`offers wait for a detail page (${detail.detailBudget} a run)`} />}
          </div>
          <Section title="Searches in run order">
            <table className="qtable">
              <thead>
                <tr>
                  <th>#</th>
                  <th>Search</th>
                  <th>Status</th>
                  <th style={{ textAlign: 'end' }}>Seen</th>
                  <th style={{ textAlign: 'end' }}>New</th>
                </tr>
              </thead>
              <tbody>
                {detail.queries.map((query, index) => (
                  <tr key={`${query.query}-${index}`} className={query.new === 0 && query.status === 'ok' ? 'zero' : ''}>
                    <td className="idx">{index + 1}</td>
                    <td>
                      {query.query === '*' ? 'whole source' : query.query}
                      {query.error && query.error !== 'disabled' && <span className="err">{query.error}</span>}
                    </td>
                    <td>
                      <span className={`tone-${QUERY_TONE[query.status] ?? 'idle'}`}>{query.status}</span>
                    </td>
                    <td className="n">{count(query.fetched)}</td>
                    <td className="n">{count(query.new)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Section>
        </>
      );
    }
    case 'store':
      return (
        <>
          <div className="facts">
            <Fact value={count(detail.inserted)} label="new job rows stored" />
            <Fact value={count(detail.forgotten)} label="reposts of removed roles dropped" />
            <Fact value={count(detail.purgedRows)} label="rows removed (closed roles)" />
            <Fact value={count(detail.purgedRoles)} label="roles removed" />
          </div>
          <p className="note">Copies of one role on several boards are joined by company and title; the best board's copy is the one you see.</p>
        </>
      );
    case 'rules':
      return detail.known ? (
        <>
          <div className="facts">
            {Object.entries(detail.byStatus).map(([status, n]) => (
              <Fact key={status} value={count(n)} label={ANALYSIS_NAMES[status] ?? status} />
            ))}
          </div>
          <p className="note">Every run re-scores every open role from your profile; only roles the rules let through go to the LLM.</p>
        </>
      ) : (
        <p className="note">The next run scored every role again, so these counts are only kept for the newest run.</p>
      );
    case 'llm':
      return (
        <>
          <div className="facts">
            <Fact value={detail.exact ? usd(detail.usd) : 'estimated'} label={detail.exact ? 'cost of this run' : 'no token data for this run'} />
            <Fact value={`${count(detail.dayCalls)} / ${count(detail.dayCap)}`} label="calls that day / daily cap" />
            {detail.exact && <Fact value={count(detail.calls)} label={`calls in this run (${count(detail.answered)} answered)`} />}
            {detail.timeLimit && <Fact value={`${detail.stopAfterMinutes} min`} label="time limit reached: the rest waits for the next run" />}
          </div>
          {detail.ipStopped && <p className="note">The IP check before the LLM failed, so no call was made.</p>}
          {detail.providers.length > 0 ? (
            <Section title="Providers">
              <table className="qtable">
                <thead>
                  <tr>
                    <th>Model</th>
                    <th style={{ textAlign: 'end' }}>Calls</th>
                    <th style={{ textAlign: 'end' }}>Tokens in / out</th>
                    <th style={{ textAlign: 'end' }}>Cost</th>
                  </tr>
                </thead>
                <tbody>
                  {detail.providers.map((item) => (
                    <tr key={`${item.provider}-${item.model}`}>
                      <td>
                        {item.model}
                        <span className="err" style={{ color: 'var(--ink-muted)' }}>
                          {item.provider}
                          {item.reasoningTokens ? ` · ${tokens(item.reasoningTokens)} reasoning` : ''}
                        </span>
                      </td>
                      <td className="n">{count(item.calls)}</td>
                      <td className="n">
                        {tokens(item.inputTokens)} / {tokens(item.outputTokens)}
                      </td>
                      <td className="n">{item.paid ? usd(item.usd) : 'free'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Section>
          ) : (
            <p className="note">Exact token counts and costs are shown here whenever this run makes LLM calls.</p>
          )}
        </>
      );
    case 'inbox':
      return (
        <>
          <div className="facts">
            <Fact value={count(detail.newAtMin)} label={`new roles at ${detail.minScore}+`} />
            <Fact value={count(detail.newAtNotify)} label={`at ${detail.notifyScore}+ (toast)`} />
            <Fact value={count(detail.inboxNow)} label={`at ${detail.minScore}+ in total, not applied`} />
            <Fact value={count(detail.applied)} label="applied or further" />
          </div>
          {detail.top.length > 0 ? (
            <Section title="Best new roles from this run">
              <ul className="joblist">
                {detail.top.map((job) => (
                  <li key={job.id}>
                    <span className={`score${job.score >= detail.notifyScore ? ' high' : ''}`}>{job.score}</span>
                    <div style={{ minWidth: 0 }}>
                      <div className="t">
                        <a href={job.url} target="_blank" rel="noreferrer noopener">
                          {job.title} <ExternalLink size={12} strokeWidth={1.5} aria-hidden="true" />
                        </a>
                      </div>
                      <div className="c">
                        {job.company ?? 'Unknown company'} · {job.source}
                        {job.stage ? ` · stage ${job.stage}` : ''}
                      </div>
                    </div>
                    <div className="role-actions">
                      <button type="button" className="btn ghost" onClick={() => onKit({ id: job.id, title: job.title })} title="Apply kit: CV choice, cover letter draft, gaps">
                        Kit
                      </button>
                      <PanelLink jobId={job.id} compact />
                    </div>
                  </li>
                ))}
              </ul>
            </Section>
          ) : (
            <p className="note">No new role from this run reached {detail.minScore}.</p>
          )}
        </>
      );
  }
}

export function DetailPanel({ node, onKit }: { node: StageNode | null; onKit: RoleAction }) {
  if (!node) return <aside className="detail glass empty">Click a stage on the map.</aside>;
  const Icon = STAGE_ICONS[node.id];
  return (
    <aside className="detail glass" aria-label={`${node.title} details`}>
      <div className="detail-head">
        <Icon size={20} strokeWidth={1.5} aria-hidden="true" style={{ color: 'var(--indigo)' }} />
        <div>
          <h2>{node.title}</h2>
          {node.countries && <div className="stage-countries">{node.countries}</div>}
        </div>
        <StatusPill status={node.status} text={node.statusText} />
      </div>
      <div className="detail-metric">
        <span className="value num">{node.metric.value}</span>
        <span className="small">{node.metric.label}</span>
      </div>
      <Body detail={node.detail} onKit={onKit} />
    </aside>
  );
}
