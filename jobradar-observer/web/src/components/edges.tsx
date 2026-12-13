import { BaseEdge, EdgeLabelRenderer, getSmoothStepPath, type Edge, type EdgeProps } from '@xyflow/react';
import { memo } from 'react';

import { type BusRoute, type FlowEdgeData } from '../flow';

type Pt = { x: number; y: number };

/** Turns an orthogonal list of waypoints into a crisp SVG path with smooth rounded corners. */
function roundedPolylinePath(points: Pt[], radius = 10): string {
  // Collapse consecutive duplicates and collinear middle points so corners stay clean.
  const pts: Pt[] = [];
  for (const pt of points) {
    const prev = pts[pts.length - 1];
    if (!prev || Math.hypot(pt.x - prev.x, pt.y - prev.y) > 0.5) pts.push(pt);
  }
  const clean: Pt[] = [];
  for (let i = 0; i < pts.length; i++) {
    const prev = clean[clean.length - 1];
    const curr = pts[i];
    const next = pts[i + 1];
    if (prev && next && ((Math.abs(prev.x - curr.x) < 0.5 && Math.abs(curr.x - next.x) < 0.5) || (Math.abs(prev.y - curr.y) < 0.5 && Math.abs(curr.y - next.y) < 0.5))) {
      continue;
    }
    clean.push(curr);
  }
  if (clean.length < 2) return '';
  let d = `M ${clean[0].x} ${clean[0].y}`;
  for (let i = 1; i < clean.length - 1; i++) {
    const p0 = clean[i - 1];
    const p1 = clean[i];
    const p2 = clean[i + 1];
    const d1 = Math.hypot(p1.x - p0.x, p1.y - p0.y);
    const d2 = Math.hypot(p2.x - p1.x, p2.y - p1.y);
    const r = Math.min(radius, d1 / 2, d2 / 2);
    const sx = p1.x - ((p1.x - p0.x) / d1) * r;
    const sy = p1.y - ((p1.y - p0.y) / d1) * r;
    const ex = p1.x + ((p2.x - p1.x) / d2) * r;
    const ey = p1.y + ((p2.y - p1.y) / d2) * r;
    d += ` L ${sx} ${sy} Q ${p1.x} ${p1.y} ${ex} ${ey}`;
  }
  const last = clean[clean.length - 1];
  d += ` L ${last.x} ${last.y}`;
  return d;
}

function busPath(sx: number, sy: number, tx: number, ty: number, route: BusRoute): string {
  switch (route.kind) {
    case 'horiz': {
      // Never overshoot narrow horizontal gaps between adjacent cards (e.g. 18px bottom-row gap).
      if (Math.abs(sy - ty) < 2) {
        return `M ${sx} ${sy} L ${tx} ${ty}`;
      }
      const midX = (sx + tx) / 2;
      return roundedPolylinePath(
        [
          { x: sx, y: sy },
          { x: midX, y: sy },
          { x: midX, y: ty },
          { x: tx, y: ty },
        ],
        6,
      );
    }
    case 'top-in': {
      const y = Math.min(Math.max(route.busY, sy + 8), ty - 8);
      return roundedPolylinePath([
        { x: sx, y: sy },
        { x: sx, y },
        { x: tx, y },
        { x: tx, y: ty },
      ]);
    }
    case 'left-in': {
      const topY = Math.max(route.topBusY, sy + 8);
      const rowY = Math.min(route.rowBusY, ty - 8);
      const spineX = Math.min(route.spineX, sx - 16, tx - 16);
      return roundedPolylinePath([
        { x: sx, y: sy },
        { x: sx, y: topY },
        { x: spineX, y: topY },
        { x: spineX, y: rowY },
        { x: tx, y: rowY },
        { x: tx, y: ty },
      ]);
    }
    case 'bot-out': {
      const y = Math.min(Math.max(route.busY, sy + 8), ty - 8);
      return roundedPolylinePath([
        { x: sx, y: sy },
        { x: sx, y },
        { x: tx, y },
        { x: tx, y: ty },
      ]);
    }
    case 'right-out': {
      const rowY = Math.max(route.rowBusY, sy + 8);
      const botY = Math.min(route.botBusY, ty - 8);
      const spineX = Math.max(route.spineX, sx + 16, tx + 16);
      return roundedPolylinePath([
        { x: sx, y: sy },
        { x: sx, y: rowY },
        { x: spineX, y: rowY },
        { x: spineX, y: botY },
        { x: tx, y: botY },
        { x: tx, y: ty },
      ]);
    }
    case 'left-cycle': {
      const spineX = Math.min(route.spineX, sx - 16, tx - 16);
      return roundedPolylinePath([
        { x: sx, y: sy },
        { x: spineX, y: sy },
        { x: spineX, y: ty },
        { x: tx, y: ty },
      ]);
    }
  }
}

const MOVING = new Set(['flow', 'active', 'warn']);

/** Arrowheads, one per edge state, referenced by the edges below. */
export function EdgeMarkers() {
  const colors: Record<string, string> = {
    flow: 'var(--indigo)',
    active: 'var(--indigo)',
    warn: 'var(--pink)',
    idle: 'rgba(236,238,250,0.35)',
    off: 'rgba(236,238,250,0.2)',
    cycle: 'var(--ink-muted)',
  };
  return (
    <svg width="0" height="0" style={{ position: 'absolute' }} aria-hidden="true">
      <defs>
        {Object.entries(colors).map(([state, color]) => (
          <marker key={state} id={`arrow-${state}`} viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
            <path d="M1 1 L9 5 L1 9 z" fill={color} />
          </marker>
        ))}
      </defs>
    </svg>
  );
}

function Flowing({ id, path, data }: { id: string; path: string; data: FlowEdgeData }) {
  const { state } = data;
  // Option 3: calm wide-spaced CSS dashes on active paths, zero SMIL <animateMotion> particles.
  return (
    <>
      <BaseEdge id={id} path={path} className={`edge-base e-${state}`} markerEnd={`url(#arrow-${state})`} />
      {MOVING.has(state) && <path d={path} className={`edge-dash e-${state}`} />}
    </>
  );
}

function Label({ x, y, data }: { x: number; y: number; data: FlowEdgeData }) {
  if (!data.label) return null;
  return (
    <EdgeLabelRenderer>
      <div className={`edge-label e-${data.state}`} style={{ transform: `translate(-50%, -50%) translate(${x}px, ${y}px)` }}>
        {data.label}
      </div>
    </EdgeLabelRenderer>
  );
}

function FlowEdgeView(props: EdgeProps<Edge<FlowEdgeData>>) {
  const data = props.data!;
  let path: string;
  let labelX = (props.sourceX + props.targetX) / 2;
  let labelY = (props.sourceY + props.targetY) / 2;
  if (data.route) {
    path = busPath(props.sourceX, props.sourceY, props.targetX, props.targetY, data.route);
  } else {
    [path, labelX, labelY] = getSmoothStepPath({
      sourceX: props.sourceX,
      sourceY: props.sourceY,
      sourcePosition: props.sourcePosition,
      targetX: props.targetX,
      targetY: props.targetY,
      targetPosition: props.targetPosition,
      borderRadius: 18,
      offset: 26,
    });
  }
  return (
    <>
      <Flowing id={props.id} path={path} data={data} />
      <Label x={labelX} y={labelY} data={data} />
    </>
  );
}

export const FlowEdge = memo(FlowEdgeView);
