import type { RunSummary } from '../api';
import { count, duration, runTone, trigger, when } from '../format';
import { StatusPill } from './StageNodeView';

interface Props {
  runs: RunSummary[];
  selectedId: string | null;
  following: boolean;
  onPick: (id: string) => void;
  onFollow: () => void;
}

/** The last runs, newest first. Picking one shows it on the map; "Follow the newest" goes back. */
export function RunStrip({ runs, selectedId, following, onPick, onFollow }: Props) {
  return (
    <section className="runs glass" aria-label="Runs">
      <div className="runs-head">
        <h2>Runs</h2>
        <span className="small">{runs.length} most recent</span>
        {!following && (
          <button type="button" className="btn" onClick={onFollow}>
            Follow the newest run
          </button>
        )}
      </div>
      <div className="run-list" role="list">
        {runs.map((run) => (
          <button
            key={run.id}
            type="button"
            role="listitem"
            className={`run-card${run.id === selectedId ? ' selected' : ''}`}
            onClick={() => onPick(run.id)}
            title={run.reason || undefined}
            aria-pressed={run.id === selectedId}
          >
            <span className="when">{when(run.startedAt)}</span>
            <span className="meta">
              <StatusPill status={runTone(run.status)} text={run.status === 'running' ? 'live' : run.status} />
              {trigger(run.trigger)}
            </span>
            <span className="meta">
              {count(run.newJobs)} new{run.durationMs ? ` · ${duration(run.durationMs)}` : ''}
            </span>
            <span className={`why${run.reason ? '' : ' calm'}`}>{run.reason || (run.status === 'running' ? 'In progress' : 'Every source finished')}</span>
          </button>
        ))}
      </div>
    </section>
  );
}
