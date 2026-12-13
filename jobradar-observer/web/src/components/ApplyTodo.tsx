import { CalendarClock, Check, ChevronDown, ExternalLink, FileText, MailCheck, Undo2 } from 'lucide-react';
import { useState } from 'react';

import { deleteJson, postJson, usePolled, type FollowUp, type Reminders } from '../api';
import { PanelLink } from '../panel';
import { followUpKey, followUpLine, visibleFollowUps } from '../todo';
import type { KitTarget } from './KitDialog';

/** The board's last day as a date ("18 Oct"): its clock time is a time-zone artefact. */
function lastDay(expiresAt: string): string {
  const at = new Date(/^\d{4}-\d{2}-\d{2}$/.test(expiresAt) ? `${expiresAt}T12:00:00Z` : expiresAt);
  return Number.isNaN(at.getTime()) ? expiresAt : at.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC' });
}

function closing(daysLeft: number): string {
  if (daysLeft <= 0) return 'closes today';
  return daysLeft === 1 ? 'closes tomorrow' : `closes in ${daysLeft} days`;
}

/**
 * What to do now for applying: the follow-ups worth doing (a good score, or a next step he set;
 * the rest are only counted), the best few first, each with Done; and good roles closing soon.
 */
export function ApplyTodo({ onKit, kitIds, bump }: { onKit: (role: KitTarget) => void; kitIds: Set<string>; bump: number }) {
  const reminders = usePolled<Reminders>('/api/reminders', 300_000, bump);
  const [expanded, setExpanded] = useState(false);
  // Marked done here, hidden at once; the next reload no longer lists them.
  const [hidden, setHidden] = useState<Set<string>>(new Set());
  const [last, setLast] = useState<FollowUp | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const data = reminders.data;
  if (!data || (data.followUps.length === 0 && data.closingSoon.length === 0 && !last)) return null;
  const view = visibleFollowUps(data.followUps, hidden, expanded);

  const done = (item: FollowUp) => {
    const key = followUpKey(item);
    setHidden((keys) => new Set(keys).add(key));
    setLast(item);
    setFailed(null);
    postJson(`/api/followups/${encodeURIComponent(item.id)}/done`, { stage: item.stage })
      .then(() => reminders.reload())
      .catch((error: Error) => {
        setHidden((keys) => {
          const next = new Set(keys);
          next.delete(key);
          return next;
        });
        setFailed(error.message);
      });
  };
  const undo = () => {
    if (!last) return;
    const item = last;
    setLast(null);
    deleteJson(`/api/followups/${encodeURIComponent(item.id)}/done?stage=${item.stage}`)
      .then(() => {
        setHidden((keys) => {
          const next = new Set(keys);
          next.delete(followUpKey(item));
          return next;
        });
        reminders.reload();
      })
      .catch((error: Error) => setFailed(error.message));
  };

  const shownMore = data.followUpsMore;
  const doneCount = data.followUpsDone;
  return (
    <section className="todo glass" aria-label="Apply to-do">
      <div className="todo-head">
        <h2>To do</h2>
        {view.shown.length + view.rest > 0 && <span className="pill">{view.shown.length + view.rest} to follow up</span>}
      </div>
      <ul className="todo-list">
        {view.shown.map((item) => (
          <li key={`f-${item.id}-${item.stage}`}>
            <MailCheck size={16} strokeWidth={1.5} aria-hidden="true" />
            <div className="todo-main">
              <span className="t">
                Follow up: {item.url ? (
                  <a href={item.url} target="_blank" rel="noreferrer noopener">
                    {item.title} <ExternalLink size={12} strokeWidth={1.5} aria-hidden="true" />
                  </a>
                ) : (
                  item.title
                )}
              </span>
              <span className="c">{followUpLine(item)}</span>
            </div>
            <div className="todo-actions">
              <button type="button" className="btn soft" onClick={() => done(item)} title="I followed this one up: take it off the list (and off the daily reminder)">
                <Check size={14} strokeWidth={1.5} aria-hidden="true" /> Done
              </button>
              <PanelLink jobId={item.id} soft />
            </div>
          </li>
        ))}
        {data.closingSoon.map((role) => (
          <li key={`c-${role.id}`}>
            <CalendarClock size={16} strokeWidth={1.5} aria-hidden="true" />
            <div className="todo-main">
              <span className="t">
                <a href={role.url} target="_blank" rel="noreferrer noopener">
                  {role.title} <ExternalLink size={12} strokeWidth={1.5} aria-hidden="true" />
                </a>
              </span>
              <span className="c">
                {[role.company, role.city, `score ${role.score}`, closing(role.daysLeft), role.expiresAt ? `listed until ${lastDay(role.expiresAt)}` : null].filter(Boolean).join(' · ')}
              </span>
            </div>
            <div className="todo-actions">
              <button type="button" className="btn soft" onClick={() => onKit({ id: role.id, title: role.title })} title="Apply kit: CV choice, cover letter draft, gaps">
                <FileText size={14} strokeWidth={1.5} aria-hidden="true" /> {kitIds.has(role.id) ? 'Kit' : 'Apply kit'}
              </button>
              <PanelLink jobId={role.id} soft />
            </div>
          </li>
        ))}
      </ul>
      {(view.rest > 0 || expanded || shownMore > 0 || doneCount > 0 || last || failed) && (
        <div className="todo-foot">
          {(view.rest > 0 || expanded) && (
            <button type="button" className="btn soft" onClick={() => setExpanded(!expanded)} aria-expanded={expanded}>
              <ChevronDown size={14} strokeWidth={1.5} aria-hidden="true" className={expanded ? 'flip' : undefined} />
              {expanded ? 'Show fewer' : `Show all ${view.shown.length + view.rest}`}
            </button>
          )}
          <span className="small">
            {[
              shownMore > 0 ? `${shownMore} more on lower-score applications: no follow-up suggested` : null,
              doneCount > 0 ? `${doneCount} done` : null,
            ]
              .filter(Boolean)
              .join(' · ')}
          </span>
          {last && (
            <button type="button" className="btn soft" onClick={undo} title={`Put "${last.title}" back on the list`}>
              <Undo2 size={14} strokeWidth={1.5} aria-hidden="true" /> Undo
            </button>
          )}
          {failed && <span className="small error">{failed}</span>}
        </div>
      )}
    </section>
  );
}
