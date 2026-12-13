import { Check, Copy, ExternalLink, FileText, LoaderCircle, RefreshCw, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';

import { getJson, postJson, type ApplyKit } from '../api';
import { usd, when } from '../format';
import { PanelLink } from '../panel';

export interface KitTarget {
  id: string;
  title: string;
}

function CopyButton({ text, label }: { text: string; label: string }) {
  const [done, setDone] = useState(false);
  return (
    <button
      type="button"
      className="btn ghost"
      onClick={() =>
        void navigator.clipboard.writeText(text).then(() => {
          setDone(true);
          window.setTimeout(() => setDone(false), 1500);
        })
      }
    >
      {done ? <Check size={14} strokeWidth={1.5} aria-hidden="true" /> : <Copy size={14} strokeWidth={1.5} aria-hidden="true" />}
      {done ? 'Copied' : label}
    </button>
  );
}

/**
 * The apply kit of one role: which CV, what to stress, the gaps, a cover letter draft, a line
 * about the work permit and questions for the recruiter. Written once by the model (paid, like
 * Ask) and kept; it is a draft to read and adapt, nothing is sent anywhere.
 */
export function KitDialog({ target, onClose, onMade }: { target: KitTarget; onClose: () => void; onMade: (id: string) => void }) {
  const [kit, setKit] = useState<ApplyKit | null>(null);
  const [loading, setLoading] = useState(true);
  const [writing, setWriting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const closeRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    setLoading(true);
    setError(null);
    getJson<{ kit: ApplyKit | null }>(`/api/jobs/${encodeURIComponent(target.id)}/kit`)
      .then((value) => setKit(value.kit))
      .catch((reason: Error) => setError(reason.message))
      .finally(() => setLoading(false));
  }, [target.id]);

  useEffect(() => {
    closeRef.current?.focus();
    const onKey = (event: KeyboardEvent) => event.key === 'Escape' && !writing && onClose();
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose, writing]);

  const write = () => {
    setWriting(true);
    setError(null);
    postJson<ApplyKit>(`/api/jobs/${encodeURIComponent(target.id)}/kit`, {})
      .then((value) => {
        setKit(value);
        onMade(target.id);
      })
      .catch((reason: Error) => setError(reason.message))
      .finally(() => setWriting(false));
  };

  const content = kit?.content;
  return (
    <div className="kit-backdrop" onClick={(event) => event.target === event.currentTarget && !writing && onClose()}>
      <div className="kit glass-strong" role="dialog" aria-modal="true" aria-labelledby="kit-title">
        <div className="kit-head">
          <FileText size={20} strokeWidth={1.5} aria-hidden="true" style={{ color: 'var(--indigo)' }} />
          <div className="kit-title">
            <h2 id="kit-title">Apply kit</h2>
            <span className="small">{kit ? [kit.title, kit.company, kit.score !== null ? `score ${kit.score}` : null].filter(Boolean).join(' · ') : target.title}</span>
          </div>
          <button type="button" className="btn ghost" onClick={onClose} ref={closeRef} aria-label="Close" disabled={writing}>
            <X size={16} strokeWidth={1.5} aria-hidden="true" />
          </button>
        </div>

        {loading && <p className="note">Loading…</p>}
        {error && <p className="search-error">{error}</p>}

        {!loading && !content && (
          <div className="kit-empty">
            <p className="note">
              One model call writes a draft from your JobRadar profile and this post: which CV to send, what to stress, the gaps,
              a cover letter, a line about the work permit and questions for the recruiter. About $0.001–0.005, from the same daily
              budget as Ask. Nothing is sent anywhere.
            </p>
            <button type="button" className="btn primary" onClick={write} disabled={writing}>
              {writing ? <LoaderCircle size={16} strokeWidth={1.5} className="spin" aria-hidden="true" /> : <FileText size={16} strokeWidth={1.5} aria-hidden="true" />}
              {writing ? 'Writing the kit…' : 'Write the kit'}
            </button>
          </div>
        )}

        {content && kit && (
          <div className="kit-body">
            <section>
              <h3 className="label section-title">CV to send</h3>
              <p>
                <b>{content.cv_version}</b> — {content.cv_reason}
              </p>
            </section>
            <section>
              <div className="kit-section-head">
                <h3 className="label section-title">Why you fit</h3>
                <CopyButton text={content.fit_summary} label="Copy" />
              </div>
              <p>{content.fit_summary}</p>
            </section>
            {content.cv_tweaks.length > 0 && (
              <section>
                <h3 className="label section-title">Stress in the CV</h3>
                <ul>
                  {content.cv_tweaks.map((item) => (
                    <li key={item}>{item}</li>
                  ))}
                </ul>
              </section>
            )}
            {content.gaps.length > 0 && (
              <section>
                <h3 className="label section-title">Gaps and how to handle them</h3>
                <ul>
                  {content.gaps.map((item) => (
                    <li key={item.gap}>
                      <b>{item.gap.replace(/[.\s]+$/, '')}:</b> {item.how_to_address}
                    </li>
                  ))}
                </ul>
              </section>
            )}
            <section>
              <div className="kit-section-head">
                <h3 className="label section-title">Cover letter (draft)</h3>
                <CopyButton text={content.cover_letter} label="Copy" />
              </div>
              <div className="kit-letter">{content.cover_letter}</div>
            </section>
            <section>
              <div className="kit-section-head">
                <h3 className="label section-title">Work permit</h3>
                <CopyButton text={content.work_permit_note} label="Copy" />
              </div>
              <p>{content.work_permit_note}</p>
            </section>
            {content.questions_to_ask.length > 0 && (
              <section>
                <div className="kit-section-head">
                  <h3 className="label section-title">Questions for the recruiter</h3>
                  <CopyButton text={content.questions_to_ask.map((item) => `- ${item}`).join('\n')} label="Copy" />
                </div>
                <ul>
                  {content.questions_to_ask.map((item) => (
                    <li key={item}>{item}</li>
                  ))}
                </ul>
              </section>
            )}
            <div className="kit-foot small">
              <span>
                Written {when(kit.createdAt)} by {kit.model} · {usd(kit.usd, 4)}. A draft: check every line before you send it.
              </span>
              {kit.url && (
                <a className="btn ghost" href={kit.url} target="_blank" rel="noreferrer noopener">
                  Open the post <ExternalLink size={12} strokeWidth={1.5} aria-hidden="true" />
                </a>
              )}
              <PanelLink jobId={target.id} />
              <button type="button" className="btn ghost" onClick={write} disabled={writing}>
                {writing ? <LoaderCircle size={14} strokeWidth={1.5} className="spin" aria-hidden="true" /> : <RefreshCw size={14} strokeWidth={1.5} aria-hidden="true" />}
                {writing ? 'Writing…' : 'Write again'}
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
