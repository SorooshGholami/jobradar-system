import { ReactFlowProvider } from '@xyflow/react';
import { ArrowRight, PanelsTopLeft } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';

import { usePolled, useLiveRun, type Costs, type Overview, type Pipeline, type RunSummary, type StageId } from './api';
import { ApplyTodo } from './components/ApplyTodo';
import { AskPanel } from './components/AskPanel';
import { CostsPanel } from './components/CostsPanel';
import { DetailPanel } from './components/DetailPanel';
import { KitDialog, type KitTarget } from './components/KitDialog';
import { PipelineMap } from './components/PipelineMap';
import { RunStrip } from './components/RunStrip';
import { StatusPill } from './components/StageNodeView';
import { Summary } from './components/Summary';
import { firstToShow } from './flow';
import { clock, dailyLine } from './format';
import { PanelUrl, initialKitTarget, panelHref } from './panel';

/** The radar mark: matched to the Lush Aurora Midnight Neon palette across Panel & Observer. */
function BrandMark() {
  return (
    <svg className="brand-mark" viewBox="0 0 32 32" aria-hidden="true">
      <defs>
        <radialGradient id="aurora-disc" cx="30%" cy="25%" r="80%">
          <stop offset="0%" stopColor="#6366f1" stopOpacity="0.45" />
          <stop offset="60%" stopColor="#262d5a" stopOpacity="0.88" />
          <stop offset="100%" stopColor="#161b3a" stopOpacity="0.96" />
        </radialGradient>
        <linearGradient id="aurora-beam" x1="0%" y1="0%" x2="100%" y2="100%">
          <stop offset="0%" stopColor="#8a8fff" />
          <stop offset="100%" stopColor="#e879f9" />
        </linearGradient>
      </defs>
      <circle cx="16" cy="16" r="13.5" fill="url(#aurora-disc)" stroke="url(#aurora-beam)" strokeWidth="1.6" />
      <circle cx="16" cy="16" r="7.5" fill="none" stroke="rgba(226,234,255,0.28)" strokeWidth="1.2" />
      <g className="brand-sweep">
        <path d="M16 16 L19.1 3.6 A12.8 12.8 0 0 1 26.8 9.2 Z" fill="url(#aurora-beam)" fillOpacity="0.34" />
        <line x1="16" y1="16" x2="26.5" y2="9.2" stroke="#e879f9" strokeWidth="1.8" strokeLinecap="round" />
      </g>
      <circle className="brand-blip" cx="21.8" cy="12.4" r="2.4" fill="#7cf0c8" />
    </svg>
  );
}

export default function App() {
  const live = useLiveRun();
  // Every list reloads at once when a run starts or ends.
  const [bump, setBump] = useState(0);
  const lastLive = useRef<string | null | undefined>(undefined);
  useEffect(() => {
    if (live === undefined) return;
    const id = live?.runId ?? null;
    if (lastLive.current !== undefined && lastLive.current !== id) setBump((value) => value + 1);
    lastLive.current = id;
  }, [live]);

  const [picked, setPicked] = useState<string | null>(null);
  const following = picked === null;
  const running = !!live;
  const overview = usePolled<Overview>('/api/overview', running ? 5000 : 30000, bump);
  const runs = usePolled<RunSummary[]>('/api/runs?limit=30', running ? 5000 : 30000, bump);
  const costs = usePolled<Costs>('/api/costs?days=30', 60000, bump);
  const pipeline = usePolled<Pipeline>(`/api/runs/${picked ?? 'latest'}/pipeline`, running ? 3000 : 30000, bump);

  const [selected, setSelected] = useState<StageId | null>(null);
  const shownRun = pipeline.data?.run.id;
  const autoPicked = useRef<string | null>(null);
  useEffect(() => {
    // Open the stage worth looking at whenever a different run comes up.
    if (pipeline.data && autoPicked.current !== pipeline.data.run.id) {
      autoPicked.current = pipeline.data.run.id;
      setSelected(firstToShow(pipeline.data));
    }
  }, [pipeline.data]);

  // Apply kits: which roles have one, and the one open in the dialog (also supports /?kit=<id> links from the panel).
  const [kitBump, setKitBump] = useState(0);
  const kits = usePolled<string[]>('/api/kits', 300_000, kitBump);
  const kitIds = useMemo(() => new Set(kits.data ?? []), [kits.data]);
  const [kitFor, setKitFor] = useState<KitTarget | null>(() => initialKitTarget(window.location.search));
  const closeKit = () => {
    setKitFor(null);
    const params = new URLSearchParams(window.location.search);
    if (params.has('kit') || params.has('title')) {
      params.delete('kit');
      params.delete('title');
      const rest = params.toString();
      window.history.replaceState({}, '', rest ? `${window.location.pathname}?${rest}` : window.location.pathname);
    }
  };

  const node = useMemo(() => pipeline.data?.nodes.find((item) => item.id === selected) ?? null, [pipeline.data, selected]);
  const error = overview.error ?? pipeline.error ?? runs.error;

  const panelUrl = overview.data?.panelUrl ?? '';

  return (
    <PanelUrl.Provider value={panelUrl}>
    <div className="page">
      <header className="topbar glass-strong">
        <div className="brand">
          <BrandMark />
          JobRadar
        </div>
        <div className="topbar-right">
          {live ? (
            <StatusPill status="running" text={`run in progress since ${clock(live.startedAt)}`} />
          ) : (
            <span className="pill tone-ok">
              <span className="dot" aria-hidden="true" />
              idle
            </span>
          )}
          {overview.data && <span className="small">{dailyLine(overview.data)}</span>}
          {panelUrl && (
            // The other system, in this tab; the panel links back here.
            <a className="btn panel-link" href={panelHref(panelUrl)} title="JobRadar's panel: Inbox, Pipeline, Mark applied">
              <PanelsTopLeft size={15} strokeWidth={2} aria-hidden="true" />
              <span>JobRadar Panel</span>
              <ArrowRight size={14} strokeWidth={2.2} className="nudge sb-flip" aria-hidden="true" />
            </a>
          )}
        </div>
      </header>

      {error && <div className="error-box">The observer cannot read JobRadar right now: {error}</div>}

      {overview.data && <Summary overview={overview.data} costs={costs.data} />}

      <div className="stage-area">
        {pipeline.data ? (
          <ReactFlowProvider>
            <PipelineMap pipeline={pipeline.data} selected={selected} onSelect={setSelected} following={following} />
          </ReactFlowProvider>
        ) : (
          <section className="map glass empty">{pipeline.error ? 'No run to show yet.' : 'Loading the pipeline…'}</section>
        )}
        <DetailPanel node={node} onKit={setKitFor} />
      </div>

      <ApplyTodo onKit={setKitFor} kitIds={kitIds} bump={bump} />

      <AskPanel onKit={setKitFor} kitIds={kitIds} />

      {kitFor && <KitDialog target={kitFor} onClose={closeKit} onMade={() => setKitBump((value) => value + 1)} />}

      {runs.data && (
        <RunStrip
          runs={runs.data}
          selectedId={shownRun ?? null}
          following={following}
          onPick={(id) => setPicked(id === runs.data?.[0]?.id ? null : id)}
          onFollow={() => setPicked(null)}
        />
      )}

      {costs.data && <CostsPanel costs={costs.data} />}
    </div>
    </PanelUrl.Provider>
  );
}
