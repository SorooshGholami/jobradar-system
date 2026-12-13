import type { Edge, Node, XYPosition } from '@xyflow/react';

import type { Pipeline, StageEdge, StageId, StageNode } from './api';

/**
 * The run as a loop: collection along the top (schedule → IP → the three sources → store),
 * down to scoring, back along the bottom (rules → LLM → Inbox), and up to the next day's run.
 */
export const POSITIONS: Record<StageId, XYPosition> = {
  schedule: { x: 0, y: 10 },
  ip: { x: 290, y: 10 },
  hexjobs: { x: 580, y: -170 },
  devitjobs: { x: 580, y: -170 },
  arbeitnow: { x: 580, y: -80 },
  jobtech: { x: 580, y: 10 },
  cvee: { x: 580, y: 100 },
  meetfrank: { x: 580, y: 190 },
  relocateme: { x: 580, y: 190 },
  eures: { x: 580, y: 190 },
  iranestekhdam: { x: 580, y: 190 },
  eestekhdam: { x: 580, y: 190 },
  indeed: { x: 580, y: 10 },
  linkedin: { x: 580, y: 190 },
  store: { x: 880, y: 10 },
  rules: { x: 880, y: 430 },
  llm: { x: 580, y: 430 },
  inbox: { x: 290, y: 430 },
};

/** Which side each connection leaves and enters (handle ids in StageNodeView). */
const SIDES: Record<string, { sourceHandle: string; targetHandle: string }> = {
  'store-rules': { sourceHandle: 'b', targetHandle: 't' },
  'rules-llm': { sourceHandle: 'l-out', targetHandle: 'r-in' },
  'llm-inbox': { sourceHandle: 'l-out', targetHandle: 'r-in' },
  'inbox-schedule': { sourceHandle: 'l-out', targetHandle: 'b-in' },
};

export type StageNodeData = { stage: StageNode; selected: boolean };
export type BusRoute =
  | { kind: 'horiz' }
  | { kind: 'top-in'; busY: number }
  | { kind: 'left-in'; topBusY: number; spineX: number; rowBusY: number }
  | { kind: 'bot-out'; busY: number }
  | { kind: 'right-out'; rowBusY: number; spineX: number; botBusY: number }
  | { kind: 'left-cycle'; spineX: number };
export type FlowEdgeData = {
  state: StageEdge['state'] | 'cycle';
  volume: number;
  label: string | null;
  route?: BusRoute;
};

function isMultiSourceGrid(pipeline: Pipeline): boolean {
  return pipeline.nodes.filter((stage) => stage.detail.kind === 'source').length > 3;
}

const CARD_WIDTH = 246;

function gridMetrics(sourceCount: number) {
  const rowCount = sourceCount > 8 ? 3 : 2;
  const cols = Math.max(4, Math.ceil(sourceCount / rowCount));
  const colW = 264;
  const gridW = (cols - 1) * colW;
  const firstRowY = rowCount === 3 ? 148 : 155;
  const rowStep = rowCount === 3 ? 160 : 165;
  const bottomY = rowCount === 3 ? firstRowY + rowCount * rowStep + 4 : 490;
  return { rowCount, cols, colW, gridW, firstRowY, rowStep, bottomY };
}

/**
 * Compact landscape layout when a run has > 3 sources:
 *   Row 0: schedule -> ip (centered over the source grid)
 *   Row 1..R: sources in 2 rows (<= 8 sources) or 3 rows (> 8 sources, e.g. 12 -> 4x3)
 *   Bottom row: inbox <- llm <- rules <- store (aligned with the 4-column grid)
 * Leaves clean inter-row corridors and outer left/right bus spines so edges never cut across cards.
 */
export function toFlowNodes(pipeline: Pipeline, selected: StageId | null, moved: Partial<Record<StageId, XYPosition>> = {}): Node<StageNodeData>[] {
  const sourceNodes = pipeline.nodes.filter((stage) => stage.detail.kind === 'source');
  const dynamicPositions: Partial<Record<StageId, XYPosition>> = {};
  if (sourceNodes.length > 3) {
    const { cols, colW, gridW, firstRowY, rowStep, bottomY } = gridMetrics(sourceNodes.length);
    dynamicPositions.schedule = { x: 0, y: 0 };
    dynamicPositions.ip = { x: Math.round(gridW / 2), y: 0 };
    sourceNodes.forEach((stage, index) => {
      const row = Math.floor(index / cols);
      const col = index % cols;
      dynamicPositions[stage.id] = { x: col * colW, y: firstRowY + row * rowStep };
    });
    const step = Math.round(gridW / 3);
    dynamicPositions.inbox = { x: 0, y: bottomY };
    dynamicPositions.llm = { x: step, y: bottomY };
    dynamicPositions.rules = { x: step * 2, y: bottomY };
    dynamicPositions.store = { x: gridW, y: bottomY };
  }
  return pipeline.nodes.map((stage) => ({
    id: stage.id,
    type: 'stage',
    position: moved[stage.id] ?? dynamicPositions[stage.id] ?? POSITIONS[stage.id],
    data: { stage, selected: stage.id === selected },
    draggable: true,
    selectable: false,
  }));
}

const ACTIVE_STATES = new Set(['flow', 'active', 'warn']);

export function toFlowEdges(pipeline: Pipeline): Edge<FlowEdgeData>[] {
  const grid = isMultiSourceGrid(pipeline);
  const sourceNodes = pipeline.nodes.filter((stage) => stage.detail.kind === 'source');
  const metrics = grid ? gridMetrics(sourceNodes.length) : null;
  const sourceRow = new Map<StageId, number>();
  if (metrics) {
    sourceNodes.forEach((stage, index) => {
      sourceRow.set(stage.id, Math.floor(index / metrics.cols));
    });
  }
  return pipeline.edges.map((edge) => {
    let handles: { sourceHandle: string; targetHandle: string };
    let label = edge.label;
    let route: BusRoute | undefined;
    if (grid && metrics) {
      const topBusY = metrics.firstRowY - 20;
      const leftSpineX = -24;
      const rightSpineX = metrics.gridW + CARD_WIDTH + 24;
      const botBusY = metrics.bottomY - 22;
      if (edge.id === 'schedule-ip') {
        handles = { sourceHandle: 'r', targetHandle: 'l' };
        route = { kind: 'horiz' };
      } else if (edge.source === 'ip') {
        handles = { sourceHandle: 'b', targetHandle: 't' };
        label = null;
        const row = sourceRow.get(edge.target) ?? 0;
        if (row === 0) {
          route = { kind: 'top-in', busY: topBusY };
        } else {
          const rowTopY = metrics.firstRowY + row * metrics.rowStep;
          route = { kind: 'left-in', topBusY, spineX: leftSpineX, rowBusY: rowTopY - 14 };
        }
      } else if (edge.target === 'store') {
        handles = { sourceHandle: 'b', targetHandle: 't' };
        label = null;
        const row = sourceRow.get(edge.source) ?? 0;
        if (row === metrics.rowCount - 1) {
          route = { kind: 'bot-out', busY: botBusY };
        } else {
          const nextRowTopY = metrics.firstRowY + (row + 1) * metrics.rowStep;
          route = { kind: 'right-out', rowBusY: nextRowTopY - 26, spineX: rightSpineX, botBusY };
        }
      } else if (edge.id === 'store-rules' || edge.id === 'rules-llm' || edge.id === 'llm-inbox') {
        handles = { sourceHandle: 'l-out', targetHandle: 'r-in' };
        label = null;
        route = { kind: 'horiz' };
      } else if (edge.id === 'inbox-schedule') {
        handles = { sourceHandle: 'l-out', targetHandle: 'l' };
        label = null;
        route = { kind: 'left-cycle', spineX: -46 };
      } else {
        handles = { sourceHandle: 'r', targetHandle: 'l' };
      }
    } else {
      handles = SIDES[edge.id] ?? { sourceHandle: 'r', targetHandle: 'l' };
    }
    const state = edge.id === 'inbox-schedule' ? 'cycle' : edge.state;
    return {
      id: edge.id,
      source: edge.source,
      target: edge.target,
      type: 'flow',
      zIndex: ACTIVE_STATES.has(state) ? 10 : 0,
      ...handles,
      data: { state, volume: edge.volume, label, route },
      selectable: false,
      focusable: false,
    };
  });
}

/** 1 to 3 moving dots by volume (log scale): a busy connection looks busier. */
export function particleCount(volume: number): number {
  if (volume <= 0) return 0;
  return Math.min(3, 1 + Math.floor(Math.log10(volume)));
}

/** The node to open first: the active stage, else the first one with a problem, else the schedule. */
export function firstToShow(pipeline: Pipeline): StageId {
  if (pipeline.activeStage) return pipeline.activeStage;
  const problem = pipeline.nodes.find((node) => node.status === 'error' || node.status === 'warn');
  return problem?.id ?? 'schedule';
}
