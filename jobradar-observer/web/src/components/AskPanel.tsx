import {
  Activity,
  ArrowUpRight,
  ChartColumn,
  CircleAlert,
  ClipboardList,
  ExternalLink,
  FileText,
  Funnel,
  History,
  LoaderCircle,
  Sparkles,
  UserRound,
  type LucideIcon,
} from 'lucide-react';
import { Fragment, useCallback, useEffect, useRef, useState, type FormEvent, type KeyboardEvent, type ReactNode } from 'react';

import { answerBlocks, inlineParts, leadingRef, listedRefs } from '../answer';
import { getJson, postJson, type AskOverview, type AskRecord, type AskRole } from '../api';
import { usd, when } from '../format';
import { PanelLink } from '../panel';

const TOOL_ICONS: Record<string, LucideIcon> = {
  search_by_meaning: Sparkles,
  find_roles: Funnel,
  count_roles: ChartColumn,
  role_details: FileText,
  my_applications: ClipboardList,
  my_profile: UserRound,
  runs_and_costs: Activity,
};

const EXAMPLES = [
  'Which 65+ Europe or remote roles have I not applied to yet?',
  'کدوم آگهی‌های ایران برای Linux یا شبکه امتیاز بالاتری دارن؟',
  'What skills do my top matches ask for most often?',
  'Summarize the last run and how much the LLM cost this month.',
];

/** One line of the answer: plain text, **bold**, and [R3] as a chip that points at the role's card. */
function inline(text: string, roles: Map<string, AskRole>, onRef: (ref: string) => void): ReactNode[] {
  return inlineParts(text).map((part, index) => {
    if (part.kind === 'bold') return <b key={index}>{part.text}</b>;
    if (part.kind === 'text') return <Fragment key={index}>{part.text}</Fragment>;
    const role = roles.get(part.ref);
    return role ? (
      <button key={index} type="button" className="ref-chip" title={[role.title, role.company].filter(Boolean).join(' · ')} onClick={() => onRef(part.ref)}>
        {part.ref}
      </button>
    ) : (
      <span key={index} className="ref-chip off">
        {part.ref}
      </span>
    );
  });
}

type RoleAction = (role: { id: string; title: string }) => void;

/** What a role card can do besides opening the post: open the apply kit. */
interface RoleActions {
  onKit: RoleAction;
  kitIds: Set<string>;
}

/** A cited role: score, title (opens the post), company · city · source · stage, Kit and Similar. */
function RoleCard({ role, note, flash, actions }: { role: AskRole; note?: ReactNode; flash: boolean; actions: RoleActions }) {
  return (
    <div className={`hit${flash ? ' flash' : ''}`} data-ref={role.ref}>
      <span className={`score${(role.score ?? 0) >= 75 ? ' high' : ''}`} title="JobRadar score">
        {role.score ?? '–'}
      </span>
      <div className="hit-main">
        <a className="t" href={role.url} target="_blank" rel="noreferrer noopener">
          <span className="ref">{role.ref}</span> {role.title} <ExternalLink size={12} strokeWidth={1.5} aria-hidden="true" />
        </a>
        <div className="c">
          {[role.company, role.city, role.source, role.stage ? `stage ${role.stage}` : null].filter(Boolean).join(' · ')}
          {role.applied && <span className="pill tone-ok applied">applied</span>}
        </div>
        {note && (
          <div className="why" dir="auto">
            {note}
          </div>
        )}
      </div>
      <div className="role-actions">
        <button type="button" className="btn ghost" onClick={() => actions.onKit({ id: role.id, title: role.title })} title="Apply kit: CV choice, cover letter draft, gaps">
          <FileText size={14} strokeWidth={1.5} aria-hidden="true" /> {actions.kitIds.has(role.id) ? 'Kit' : 'Apply kit'}
        </button>
        <PanelLink jobId={role.id} compact />
      </div>
    </div>
  );
}

/**
 * The answer as paragraphs and lists, each left or right to left by its own text. A list item that
 * starts with a cited role ("- [R3] reason") is that role's card, with the reason under it.
 */
function AnswerText({ text, roles, onRef, flash, actions }: { text: string; roles: AskRole[]; onRef: (ref: string) => void; flash: string | null; actions: RoleActions }) {
  const byRef = new Map(roles.map((role) => [role.ref, role]));
  return (
    <div className="ask-text">
      {answerBlocks(text).map((block, index) =>
          block.list ? (
            <ul key={index} dir="auto">
              {block.lines.map((line, item) => {
                const lead = leadingRef(line);
                const role = lead ? byRef.get(lead.ref) : undefined;
                return role && lead ? (
                  <li key={item} className="role-item">
                    <RoleCard role={role} note={lead.rest ? inline(lead.rest, byRef, onRef) : undefined} flash={flash === role.ref} actions={actions} />
                  </li>
                ) : (
                  <li key={item}>{inline(line, byRef, onRef)}</li>
                );
              })}
            </ul>
          ) : (
            <p key={index} dir="auto">
              {block.lines.map((line, item) => (
                <Fragment key={item}>
                  {item > 0 && <br />}
                  {inline(line, byRef, onRef)}
                </Fragment>
              ))}
            </p>
          ),
        )}
    </div>
  );
}

function seconds(record: AskRecord): string {
  if (!record.finishedAt) return '';
  return `${Math.max(1, Math.round((Date.parse(record.finishedAt) - Date.parse(record.askedAt)) / 1000))} s`;
}

/** Ask JobRadar (phase 4): a question in English or Persian, answered from JobRadar's data by an LLM with read-only tools. */
export function AskPanel({ onKit, kitIds }: RoleActions) {
  const actions: RoleActions = { onKit, kitIds };
  const [overview, setOverview] = useState<AskOverview | null>(null);
  const [current, setCurrent] = useState<AskRecord | null>(null);
  const [question, setQuestion] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const [flash, setFlash] = useState<string | null>(null);
  const answerRef = useRef<HTMLElement>(null);

  const loadOverview = useCallback(() => {
    getJson<AskOverview>('/api/ask')
      .then((value) => {
        setOverview(value);
        // After a reload, pick up a question still being answered.
        setCurrent((shown) => shown ?? (value.running ? value.recent.find((item) => item.id === value.running) ?? null : null));
      })
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    loadOverview();
  }, [loadOverview]);

  const running = current?.status === 'running';
  const currentId = current?.id;
  useEffect(() => {
    if (!running || !currentId) return;
    const timer = window.setInterval(() => {
      getJson<AskRecord>(`/api/ask/${currentId}`)
        .then((value) => {
          setCurrent((shown) => (shown?.id === value.id ? value : shown));
          if (value.status !== 'running') loadOverview();
        })
        .catch((reason: Error) => setError(reason.message));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [running, currentId, loadOverview]);

  const send = (text: string) => {
    const trimmed = text.trim();
    if (trimmed.length < 3) {
      setError('Write a question first.');
      return;
    }
    setSending(true);
    setError(null);
    // With an answer on screen, the next question follows it up (New question starts over).
    const parentId = current?.status === 'done' ? current.id : undefined;
    postJson<AskRecord>('/api/ask', { question: trimmed, parentId })
      .then((record) => {
        setCurrent(record);
        setQuestion('');
        loadOverview();
      })
      .catch((reason: Error) => setError(reason.message))
      .finally(() => setSending(false));
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    send(question);
  };

  // The box grows with the question (one line up to the CSS max-height) instead of a drag handle.
  const inputRef = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    const box = inputRef.current;
    if (!box) return;
    box.style.height = 'auto';
    box.style.height = `${box.scrollHeight}px`;
  }, [question]);

  const onKey = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      send(question);
    }
  };

  /** An earlier question, with the turns before it. */
  const open = (item: AskRecord) => {
    setCurrent(item);
    getJson<AskRecord>(`/api/ask/${item.id}`)
      .then((value) => setCurrent((shown) => (shown?.id === value.id ? value : shown)))
      .catch(() => undefined);
  };

  const showRef = (ref: string) => {
    const card = answerRef.current?.querySelector<HTMLElement>(`[data-ref="${ref}"]`);
    card?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    setFlash(ref);
    window.setTimeout(() => setFlash((value) => (value === ref ? null : value)), 1600);
  };

  const today = overview?.today;
  const limitReached = !!today && (today.questions >= today.maxQuestions || today.usd >= today.maxUsd);
  const earlier = (overview?.recent ?? []).filter((item) => item.id !== current?.id);
  // Roles the answer's lists already show as cards are not repeated below it.
  const listed = current?.answer ? listedRefs(current.answer) : new Set<string>();
  const cards = (current?.roles ?? []).filter((role) => !listed.has(role.ref));

  return (
    <section className="ask glass" aria-label="Ask JobRadar">
      <div className="ask-head">
        <h2>Ask JobRadar</h2>
        {overview && (
          <span className="small">
            {overview.model ?? 'no model'} · read only · {today?.questions ?? 0} of {today?.maxQuestions ?? 0} questions today · {usd(today?.usd ?? 0, 3)} of {usd(today?.maxUsd ?? 0, 2)}
          </span>
        )}
      </div>

      <form className="ask-form" onSubmit={submit}>
        <div className="ask-box">
          <Sparkles size={17} strokeWidth={2} aria-hidden="true" />
          <textarea
            ref={inputRef}
            className="ask-input"
            dir="auto"
            rows={1}
            value={question}
            maxLength={500}
            onChange={(event) => {
              setQuestion(event.target.value);
              if (error) setError(null);
            }}
            onKeyDown={onKey}
            placeholder={
              current?.status === 'done'
                ? 'Ask a follow-up about this answer (or press New question to start over)'
                : 'Ask in English or Persian, e.g. which 65+ Europe or Iran roles fit me best?'
            }
            aria-label="Your question about JobRadar's roles, runs or costs"
          />
        </div>
        <button type="submit" className="btn primary" disabled={sending || running || overview?.enabled === false || limitReached}>
          {running ? (
            <>
              <LoaderCircle size={16} strokeWidth={2} className="spin" aria-hidden="true" /> Answering…
            </>
          ) : (
            <>
              <span>Ask</span>
              <ArrowUpRight size={17} strokeWidth={2.4} aria-hidden="true" />
            </>
          )}
        </button>
      </form>
      {overview?.enabled === false && <p className="note">Ask is turned off in the observer config (ask.enabled).</p>}
      {limitReached && !running && <p className="note">Today's Ask limit is reached; it opens again tomorrow (or raise it in the observer config).</p>}
      {error && <p className="search-error">{error}</p>}

      {!current && (
        <div className="ask-examples" aria-label="Example questions">
          {EXAMPLES.map((example) => (
            <button key={example} type="button" className="chip" dir="auto" onClick={() => setQuestion(example)}>
              {example}
            </button>
          ))}
        </div>
      )}

      {current && (
        <article className="ask-answer" aria-live="polite" aria-busy={running} ref={answerRef}>
          {current.history && current.history.length > 0 && (
            <ol className="ask-thread" aria-label="Earlier in this conversation">
              {current.history.map((turn) => (
                <li key={turn.id}>
                  <p className="ask-q small-q" dir="auto">
                    {turn.question}
                  </p>
                  {turn.answer && (
                    <p className="ask-prev" dir="auto">
                      {turn.answer.replace(/\*\*/g, '')}
                    </p>
                  )}
                </li>
              ))}
            </ol>
          )}
          <p className="ask-q" dir="auto">
            {current.question}
          </p>
          {(current.steps.length > 0 || running) && (
            <ol className="ask-steps">
              {current.steps.map((step, index) => {
                const Icon = TOOL_ICONS[step.tool] ?? Sparkles;
                return (
                  <li key={index} className={step.error ? 'tone-error' : undefined}>
                    <Icon size={14} strokeWidth={1.5} aria-hidden="true" />
                    <span className="label-text">{step.label}</span>
                    <span className="meta">{step.error ? 'failed' : step.found !== null ? `${step.found} found` : ''}</span>
                  </li>
                );
              })}
              {running && (
                <li className="pending">
                  <LoaderCircle size={14} strokeWidth={1.5} className="spin" aria-hidden="true" />
                  <span className="label-text">{current.modelCalls === 0 ? 'Checking the network, then asking the model…' : 'The model is thinking…'}</span>
                </li>
              )}
            </ol>
          )}

          {current.answer && <AnswerText text={current.answer} roles={current.roles} onRef={showRef} flash={flash} actions={actions} />}
          {current.error && (
            <p className={`ask-error ${current.status === 'refused' ? 'tone-warn' : 'tone-error'}`}>
              <CircleAlert size={16} strokeWidth={1.5} aria-hidden="true" /> {current.error}
            </p>
          )}

          {cards.length > 0 && (
            <ul className="hits ask-roles">
              {cards.map((role) => (
                <li key={role.ref}>
                  <RoleCard role={role} flash={flash === role.ref} actions={actions} />
                </li>
              ))}
            </ul>
          )}

          {current.status !== 'running' && (
            <div className="ask-foot small">
              {[
                `${current.modelCalls} model call${current.modelCalls === 1 ? '' : 's'}`,
                usd(current.usd, 4),
                seconds(current),
                when(current.askedAt),
              ]
                .filter(Boolean)
                .join(' · ')}
              <button type="button" className="btn ghost" onClick={() => setCurrent(null)}>
                New question
              </button>
            </div>
          )}
        </article>
      )}

      {earlier.length > 0 && (
        <details className="ask-history">
          <summary>
            <History size={14} strokeWidth={1.5} aria-hidden="true" /> Earlier questions ({earlier.length})
          </summary>
          <ul>
            {earlier.map((item) => (
              <li key={item.id}>
                <button type="button" className="ask-old" onClick={() => open(item)}>
                  <span dir="auto">{item.question}</span>
                  <span className="meta">
                    {item.status === 'done' ? usd(item.usd, 4) : item.status} · {when(item.askedAt)}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}
