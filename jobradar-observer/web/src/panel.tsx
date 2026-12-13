import { PanelsTopLeft } from 'lucide-react';
import { createContext, useContext } from 'react';

/** JobRadar's panel address (from /api/overview); "" until it is known. */
export const PanelUrl = createContext('');

/** The panel's Inbox, or one role's drawer in it (the panel reads /?job=<id>). */
export function panelHref(base: string, jobId?: string): string {
  return jobId ? `${base}/?job=${encodeURIComponent(jobId)}` : `${base}/`;
}

/** Parse /?kit=<job_id>&title=<title> links opened from JobRadar Panel's Apply kit button. */
export function initialKitTarget(search: string): { id: string; title: string } | null {
  const params = new URLSearchParams(search);
  const id = params.get('kit')?.trim();
  if (!id) return null;
  return { id, title: params.get('title')?.trim() || 'Apply kit' };
}

/**
 * Opens a role in JobRadar's panel, in this tab (asked for on 2026-10-18: one click from either
 * system to the other; Back returns). Marking it applied happens there. `compact` is the icon alone
 * (the top bar's panel icon), for role cards where the label cost the title ~70 px; `soft` the
 * pill button next to Kit in To do.
 */
export function PanelLink({ jobId, compact = false, soft = false }: { jobId: string; compact?: boolean; soft?: boolean }) {
  const base = useContext(PanelUrl);
  if (!base) return null;
  const title = "Open this role in JobRadar's panel (Mark applied is there)";
  return (
    <a className={soft ? 'btn soft' : compact ? 'btn ghost icon-only' : 'btn ghost'} href={panelHref(base, jobId)} title={title} aria-label={compact ? title : undefined}>
      <PanelsTopLeft size={14} strokeWidth={1.5} aria-hidden="true" />
      {!compact && ' Panel'}
    </a>
  );
}
