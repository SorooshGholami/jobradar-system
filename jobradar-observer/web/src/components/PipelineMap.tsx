import '@xyflow/react/dist/style.css';

import { Background, BackgroundVariant, Controls, ReactFlow, useNodesState, useReactFlow, type Node } from '@xyflow/react';
import { useEffect, useMemo, useRef } from 'react';

import type { Pipeline, StageId } from '../api';
import { toFlowEdges, toFlowNodes, type StageNodeData } from '../flow';
import { trigger, when, runTone } from '../format';
import { EdgeMarkers, FlowEdge } from './edges';
import StageNodeView, { StatusPill } from './StageNodeView';

const nodeTypes = { stage: StageNodeView };
const edgeTypes = { flow: FlowEdge };

function FitOnLayout({ layoutKey }: { layoutKey: string }) {
  const { fitView } = useReactFlow();
  const prev = useRef(layoutKey);
  useEffect(() => {
    if (prev.current !== layoutKey) {
      prev.current = layoutKey;
      requestAnimationFrame(() => fitView({ padding: 0.045, duration: 220 }));
    }
  }, [layoutKey, fitView]);
  return null;
}

interface Props {
  pipeline: Pipeline;
  selected: StageId | null;
  onSelect: (id: StageId) => void;
  following: boolean;
}

export function PipelineMap({ pipeline, selected, onSelect, following }: Props) {
  const layoutKey = pipeline.nodes.map((node) => node.id).join(',');
  const prevLayout = useRef(layoutKey);
  const [nodes, setNodes, onNodesChange] = useNodesState<Node<StageNodeData>>(toFlowNodes(pipeline, selected));
  const edges = useMemo(() => toFlowEdges(pipeline), [pipeline]);

  // New numbers every few seconds; keep where the user dragged each node, unless the node set changed.
  useEffect(() => {
    const layoutChanged = prevLayout.current !== layoutKey;
    prevLayout.current = layoutKey;
    setNodes((previous) => {
      if (layoutChanged) return toFlowNodes(pipeline, selected);
      const byId = new Map(previous.map((node) => [node.id, node]));
      return toFlowNodes(pipeline, selected).map((node) => {
        const old = byId.get(node.id);
        return old ? { ...old, data: node.data } : node;
      });
    });
  }, [pipeline, selected, layoutKey, setNodes]);

  const { run } = pipeline;
  return (
    <section className="map glass" aria-label="Pipeline map">
      <EdgeMarkers />
      <div className="map-head">
        <span className="map-title">{pipeline.live ? 'Running now' : when(run.startedAt)}</span>
        <StatusPill status={runTone(run.status)} text={run.status} />
        <span className="small">{trigger(run.trigger)}{following && !pipeline.live ? ' · newest run' : ''}</span>
        {run.reason && <span className="reason">{run.reason}</span>}
      </div>
      <div className="map-canvas">
        <ReactFlow
          nodes={nodes}
          edges={edges}
          nodeTypes={nodeTypes}
          edgeTypes={edgeTypes}
          onNodesChange={onNodesChange}
          onNodeClick={(_, node) => onSelect(node.id as StageId)}
          nodesConnectable={false}
          elementsSelectable={false}
          fitView
          fitViewOptions={{ padding: 0.045 }}
          minZoom={0.4}
          maxZoom={1.75}
          zoomOnScroll={false}
          preventScrolling={false}
          colorMode="dark"
          style={{ background: 'transparent' }}
        >
          <FitOnLayout layoutKey={layoutKey} />
          <Background variant={BackgroundVariant.Dots} gap={24} size={1.3} color="rgba(226,234,255,0.2)" />
          <Controls showInteractive={false} position="top-right" />
        </ReactFlow>
      </div>
      <div className="map-legend">
        <span><i className="legend-swatch" style={{ background: 'var(--indigo)' }} />jobs flowing</span>
        <span><i className="legend-swatch" style={{ background: 'var(--pink)' }} />limited or at a cap</span>
        <span><i className="legend-swatch" style={{ background: 'var(--ink-muted)' }} />next run, or not used</span>
      </div>
    </section>
  );
}
