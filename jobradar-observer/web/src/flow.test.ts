import { describe, expect, it } from 'vitest';

import type { Pipeline, StageNode } from './api';
import { POSITIONS, firstToShow, particleCount, toFlowEdges, toFlowNodes } from './flow';

const stage = (id: StageNode['id'], status: StageNode['status'] = 'ok'): StageNode => ({
  id,
  title: id,
  status,
  statusText: status,
  metric: { value: '0', label: '' },
  lines: [],
  detail: { kind: 'store', inserted: 0, forgotten: 0, purgedRows: 0, purgedRoles: 0 },
});

const pipeline = (overrides: Partial<Pipeline> = {}): Pipeline => ({
  run: { id: 'r', trigger: 'scheduler', startedAt: '', finishedAt: null, status: 'ok', reason: '', durationMs: null, newJobs: 0, sources: [] },
  live: false,
  activeStage: null,
  nodes: (['schedule', 'ip', 'hexjobs', 'indeed', 'linkedin', 'store', 'rules', 'llm', 'inbox'] as const).map((id) => stage(id)),
  edges: [
    { id: 'store-rules', source: 'store', target: 'rules', volume: 5, state: 'flow', label: null },
    { id: 'inbox-schedule', source: 'inbox', target: 'schedule', volume: 1, state: 'idle', label: 'next run' },
    { id: 'ip-hexjobs', source: 'ip', target: 'hexjobs', volume: 59, state: 'flow', label: '59 searches' },
  ],
  ...overrides,
});

describe('flow', () => {
  it('lays the run out as a loop: collection on top, scoring along the bottom', () => {
    expect(POSITIONS.store.y).toBeLessThan(POSITIONS.rules.y);
    expect(POSITIONS.rules.x).toBeGreaterThan(POSITIONS.llm.x);
    expect(POSITIONS.llm.x).toBeGreaterThan(POSITIONS.inbox.x);
    const nodes = toFlowNodes(pipeline(), 'llm', { llm: { x: 1, y: 2 } });
    expect(nodes.find((node) => node.id === 'llm')).toMatchObject({ position: { x: 1, y: 2 }, data: { selected: true, stage: { id: 'llm' } } });
  });

  it('routes the loop edges through their own sides', () => {
    const edges = Object.fromEntries(toFlowEdges(pipeline()).map((edge) => [edge.id, edge]));
    expect(edges['store-rules']).toMatchObject({ sourceHandle: 'b', targetHandle: 't', type: 'flow' });
    expect(edges['inbox-schedule']).toMatchObject({ sourceHandle: 'l-out', targetHandle: 'b-in', data: { state: 'cycle' } });
    expect(edges['ip-hexjobs']).toMatchObject({ sourceHandle: 'r', targetHandle: 'l' });
  });

  it('shows more moving dots on busier connections', () => {
    expect([0, 1, 9, 10, 3330].map(particleCount)).toEqual([0, 1, 1, 2, 3]);
  });

  it('opens the active stage, else the first problem', () => {
    expect(firstToShow(pipeline({ activeStage: 'indeed' }))).toBe('indeed');
    const nodes = pipeline().nodes.map((node) => (node.id === 'linkedin' ? stage('linkedin', 'warn') : node));
    expect(firstToShow(pipeline({ nodes }))).toBe('linkedin');
    expect(firstToShow(pipeline())).toBe('schedule');
  });

  it('lays out multi-source runs in a compact 2-row landscape grid', () => {
    const src = (id: StageNode['id']): StageNode => ({
      ...stage(id),
      countries: 'NL · DE',
      detail: { kind: 'source', source: id as any, queries: [], waits: 0, deferred: null, detailBudget: null, forgotten: 0, durationMs: null, notInRun: false, ticks: null },
    });
    const multi = pipeline({
      nodes: [
        stage('schedule'),
        stage('ip'),
        src('hexjobs'),
        src('devitjobs'),
        src('arbeitnow'),
        src('jobtech'),
        src('cvee'),
        src('meetfrank'),
        src('indeed'),
        src('linkedin'),
        stage('store'),
        stage('rules'),
        stage('llm'),
        stage('inbox'),
      ],
      edges: [
        { id: 'schedule-ip', source: 'schedule', target: 'ip', volume: 1, state: 'flow', label: null },
        { id: 'ip-devitjobs', source: 'ip', target: 'devitjobs', volume: 2, state: 'flow', label: '2 searches' },
        { id: 'devitjobs-store', source: 'devitjobs', target: 'store', volume: 50, state: 'flow', label: '50 new' },
        { id: 'store-rules', source: 'store', target: 'rules', volume: 50, state: 'flow', label: null },
        { id: 'rules-llm', source: 'rules', target: 'llm', volume: 50, state: 'flow', label: '50 calls' },
        { id: 'llm-inbox', source: 'llm', target: 'inbox', volume: 12, state: 'flow', label: '12 good' },
      ],
    });
    const flowNodes = toFlowNodes(multi, null);
    const byId = Object.fromEntries(flowNodes.map((n) => [n.id, n.position]));
    // 8 sources -> 2 rows of 4 columns; total height stays compact (<= 500px top-to-bottom y).
    expect(byId.devitjobs.y).toBe(155);
    expect(byId.cvee.y).toBe(320);
    expect(byId.store.y).toBe(490);
    expect(byId.inbox.x).toBeLessThan(byId.llm.x);
    expect(byId.llm.x).toBeLessThan(byId.rules.x);
    expect(byId.rules.x).toBeLessThan(byId.store.x);
    const flowEdges = Object.fromEntries(toFlowEdges(multi).map((e) => [e.id, e]));
    expect(flowEdges['ip-devitjobs']).toMatchObject({ sourceHandle: 'b', targetHandle: 't' });
    expect(flowEdges['store-rules']).toMatchObject({ sourceHandle: 'l-out', targetHandle: 'r-in', data: { route: { kind: 'horiz' } } });
    expect(flowEdges['rules-llm']).toMatchObject({ data: { label: null, route: { kind: 'horiz' } } });
    expect(flowEdges['llm-inbox']).toMatchObject({ data: { label: null, route: { kind: 'horiz' } } });
  });

  it('lays out 12 sources in a 4x3 grid so fitView stays large', () => {
    const src = (id: StageNode['id']): StageNode => ({
      ...stage(id),
      countries: 'IR',
      detail: { kind: 'source', source: id as any, queries: [], waits: 0, deferred: null, detailBudget: null, forgotten: 0, durationMs: null, notInRun: false, ticks: null },
    });
    const twelve = pipeline({
      nodes: [
        stage('schedule'),
        stage('ip'),
        src('hexjobs'), src('devitjobs'), src('arbeitnow'), src('jobtech'),
        src('cvee'), src('meetfrank'), src('relocateme'), src('eures'),
        src('iranestekhdam'), src('eestekhdam'), src('indeed'), src('linkedin'),
        stage('store'), stage('rules'), stage('llm'), stage('inbox'),
      ],
      edges: [],
    });
    const byId = Object.fromEntries(toFlowNodes(twelve, null).map((n) => [n.id, n.position]));
    // 3 rows of 4 columns with clean 40px inter-row bus corridors: max x stays at 792.
    expect(byId.jobtech).toEqual({ x: 792, y: 148 });
    expect(byId.cvee).toEqual({ x: 0, y: 308 });
    expect(byId.iranestekhdam).toEqual({ x: 0, y: 468 });
    expect(byId.linkedin).toEqual({ x: 792, y: 468 });
    expect(byId.store).toEqual({ x: 792, y: 632 });
  });
});
