import { Handle, Position, type Node, type NodeProps } from '@xyflow/react';
import {
  BrainCircuit,
  Briefcase,
  Building2,
  CalendarClock,
  Code2,
  Compass,
  Database,
  FileSearch,
  Globe,
  Hexagon,
  Inbox,
  Landmark,
  ListFilter,
  Plane,
  Search,
  Users,
  type LucideIcon,
} from 'lucide-react';
import { memo } from 'react';

import type { StageId } from '../api';
import type { StageNodeData } from '../flow';

export const STAGE_ICONS: Record<StageId, LucideIcon> = {
  schedule: CalendarClock,
  ip: Globe,
  hexjobs: Hexagon,
  devitjobs: Code2,
  arbeitnow: Briefcase,
  jobtech: Building2,
  cvee: FileSearch,
  meetfrank: Compass,
  relocateme: Plane,
  eures: Landmark,
  iranestekhdam: Briefcase,
  eestekhdam: Building2,
  indeed: Search,
  linkedin: Users,
  store: Database,
  rules: ListFilter,
  llm: BrainCircuit,
  inbox: Inbox,
};

export function StatusPill({ status, text }: { status: string; text: string }) {
  return (
    <span className={`pill tone-${status}${status === 'running' ? ' live' : ''}`}>
      <span className="dot" aria-hidden="true" />
      {text}
    </span>
  );
}

function StageNodeView({ data: { stage: data, selected } }: NodeProps<Node<StageNodeData>>) {
  const Icon = STAGE_ICONS[data.id];
  return (
    <div className={`stage s-${data.status}${selected ? ' selected' : ''}`} aria-label={`${data.title}: ${data.statusText}`}>
      <Handle type="target" position={Position.Left} id="l" />
      <Handle type="target" position={Position.Top} id="t" />
      <Handle type="target" position={Position.Right} id="r-in" />
      <Handle type="target" position={Position.Bottom} id="b-in" />
      <div className="stage-head">
        <Icon size={18} strokeWidth={1.5} aria-hidden="true" />
        <span className="stage-title">{data.title}</span>
        <StatusPill status={data.status} text={data.statusText} />
      </div>
      {data.countries && <div className="stage-countries">{data.countries}</div>}
      <div className="stage-metric">
        <b className="num">{data.metric.value}</b>
        <span>{data.metric.label}</span>
      </div>
      <div className="stage-lines">
        {data.lines.map((line) => (
          <div key={line}>{line}</div>
        ))}
      </div>
      {data.status === 'running' && <div className="scan" aria-hidden="true" />}
      <Handle type="source" position={Position.Right} id="r" />
      <Handle type="source" position={Position.Bottom} id="b" />
      <Handle type="source" position={Position.Left} id="l-out" />
      <Handle type="source" position={Position.Top} id="t-out" />
    </div>
  );
}

export default memo(StageNodeView);
