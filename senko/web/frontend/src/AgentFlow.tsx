import { memo, useMemo, useRef, useState } from "react";
import {
  Background,
  Controls,
  Handle,
  MarkerType,
  MiniMap,
  Panel,
  Position,
  ReactFlow,
  type Edge,
  type ReactFlowInstance,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { Bug, Flag, Lightbulb, MessageSquareText, PlayCircle, Target as TargetIcon, X, Zap } from "lucide-react";
import type { Flow, FlowEdgeKind, FlowNode, FlowNodeType, LiveAgent } from "./api";
import { SEV_COLOR, SeverityBadge } from "./charts";
import { MISSION_ROLES, roleStyle } from "./roles";
import { Button, cx } from "./ui";

/** Node kinds: fixed colors, always shown with an icon and a text label. */
export const NODE_STYLE: Record<FlowNodeType, { label: string; color: string; Icon: typeof Flag }> = {
  start: { label: "Start", color: "#94a3b8", Icon: PlayCircle },
  goal: { label: "Goal", color: "#34d399", Icon: TargetIcon },
  intent: { label: "Intent", color: "#1fb6ff", Icon: Zap },
  fact: { label: "Fact", color: "#fbbf24", Icon: Flag },
  vuln: { label: "Vuln", color: "#ff4d6d", Icon: Bug },
  hint: { label: "Hint", color: "#c084fc", Icon: Lightbulb },
};

export const EDGE_STYLE: Record<FlowEdgeKind, { label: string; color: string; dash?: string; animated?: boolean }> = {
  spawn: { label: "Spawned", color: "#34d399" },
  handoff: { label: "Picked up next", color: "#c084fc", dash: "6 4", animated: true },
  message: { label: "Message", color: "#7df9ff", dash: "2 4" },
  output: { label: "Produced", color: "#f5a524" },
  steer: { label: "Operator steer", color: "#ff8ad8", dash: "6 4" },
};

const NODE_W = 250;
const NODE_H = 92;

const STATUS_DOT: Record<string, string> = {
  running: "bg-bolt animate-pulse",
  waiting: "bg-amber-300",
  completed: "bg-emerald-400",
  delivered: "bg-emerald-400",
  queued: "bg-amber-300",
  stopped: "bg-slate-400",
  failed: "bg-red-400",
  crashed: "bg-red-400",
  rejected: "bg-red-400",
};

type CardData = { node: FlowNode; selected: boolean; dim?: boolean };

const FlowCard = memo(function FlowCard({ data }: NodeProps<Node<CardData>>) {
  const { node, selected, dim } = data;
  const style = NODE_STYLE[node.type];
  const accent = node.type === "vuln" && node.severity ? SEV_COLOR[node.severity] : style.color;
  const live = node.status === "running";
  // Mission runs (STEP 7D): an agent's card carries its role's colour and badge.
  const role = node.role && (node.type === "goal" || node.type === "intent") ? roleStyle(node.role) : null;
  return (
    <div
      className={cx(
        "rounded-lg border bg-[#0b0f16] px-3 py-2 text-left shadow-lg transition-[border-color,opacity] duration-200",
        selected ? "border-bolt-bright" : "border-line-strong hover:border-slate-400",
        dim && "opacity-30"
      )}
      style={{
        width: NODE_W,
        height: NODE_H,
        boxShadow: live ? `0 0 14px ${(role?.hex ?? accent) + "55"}` : undefined,
        borderLeft: role ? `4px solid ${role.hex}` : undefined,
      }}
    >
      <Handle type="target" position={Position.Left} className="!h-2 !w-2 !border-0 !bg-slate-600" />
      <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide" style={{ color: accent }}>
        <style.Icon className="h-3.5 w-3.5" />
        {style.label}
        {node.source === "operator" && <span className="normal-case text-slate-400">· operator</span>}
        <span className="ml-auto flex items-center gap-1 normal-case tracking-normal text-slate-400">
          {node.type === "vuln" && node.severity ? (
            <span className="font-medium" style={{ color: accent }}>
              {node.severity}
              {node.cvss != null && ` ${node.cvss}`}
            </span>
          ) : (
            node.status && (
              <>
                <span className={cx("h-1.5 w-1.5 rounded-full", STATUS_DOT[node.status] ?? "bg-slate-500")} />
                {node.status}
              </>
            )
          )}
        </span>
      </div>
      <p className="mt-1 line-clamp-2 text-[13px] leading-snug text-slate-100">{node.label}</p>
      <div className="mt-1 flex items-center gap-2 truncate text-[11px] text-slate-500">
        {node.type !== "goal" && node.type !== "intent" && node.agent_name && <span className="truncate">{node.agent_name}</span>}
        {(node.type === "goal" || node.type === "intent") && (
          <>
            {role && (
              <span className="inline-flex shrink-0 items-center gap-1 font-semibold" style={{ color: role.hex }}>
                <role.icon className="h-3 w-3" /> {role.label}
              </span>
            )}
            {!(role && node.type === "goal" && node.agent_name === role.label) && (
              <span className="truncate">{node.type === "goal" ? node.agent_name : node.agent_id}</span>
            )}
            {node.current_tool && live ? (
              <span className="ml-auto truncate font-mono text-bolt-bright">{node.current_tool}…</span>
            ) : (
              node.tool_calls != null && <span className="ml-auto">{node.tool_calls} tools</span>
            )}
          </>
        )}
      </div>
      <Handle type="source" position={Position.Right} className="!h-2 !w-2 !border-0 !bg-slate-600" />
    </div>
  );
});

/** A faint band behind each agent's row, so a lane reads left to right at a glance. */
const LaneBand = memo(function LaneBand({ data }: NodeProps<Node<{ w: number; odd: boolean; label?: string; color?: string }>>) {
  return (
    <div
      className="pointer-events-none rounded-md"
      style={{
        width: data.w,
        height: ROW_H - 8,
        background: data.odd ? "rgba(125,249,255,0.022)" : "rgba(255,255,255,0.008)",
        borderLeft: data.color ? `2px solid ${data.color}55` : undefined,
      }}
    />
  );
});

const nodeTypes = { card: FlowCard, lane: LaneBand };

type Layout = { nodes: Node<CardData>[]; edges: Edge[]; width: number; height: number };

const COL_W = NODE_W + 56;
const ROW_H = NODE_H + 30;

/** Where every node already sits: kept across live updates so nothing jumps. */
type Placement = { runId: string | null | undefined; pos: Map<string, { col: number; row: number }>; rows: number; next: Map<string, number> };

function newPlacement(runId: string | null | undefined): Placement {
  return { runId, pos: new Map(), rows: 1, next: new Map() };
}

const byTime = (a: FlowNode, b: FlowNode) => String(a.at ?? "").localeCompare(String(b.at ?? ""));

/**
 * Stable lane layout (v0.9.0a). Each agent gets its own row, in the order agents
 * appeared (newest at the bottom); its column is its depth in the spawn tree
 * (Start, then Nexus, Cortex, Strikers). What an agent produced (facts, findings,
 * hints, operator steers) follows to the right of it in time order. A node keeps its
 * place once shown, so live updates only add nodes at the bottom or the right.
 */
function place(flow: Flow, placed: Placement): void {
  const nodes = new Map(flow.nodes.map((n) => [n.id, n]));
  const parentOf = new Map<string, string>();
  for (const e of flow.edges) if (e.kind === "spawn") parentOf.set(e.target, e.source);
  if (!placed.pos.has("start") && nodes.has("start")) {
    placed.pos.set("start", { col: 0, row: 0 });
    placed.next.set("start", 1);
  }
  const depth = (id: string): number => {
    let d = 0;
    for (let cur = parentOf.get(id); cur && cur !== "start" && d < 12; cur = parentOf.get(cur)) d++;
    return d + 1;
  };
  const agents = flow.nodes.filter((n) => (n.type === "goal" || n.type === "intent") && !placed.pos.has(n.id)).sort(byTime);
  for (const a of agents) {
    // Row 0 is the run's own lane (Start, operator notes); agents start at row 1.
    const row = placed.rows;
    const col = depth(a.id);
    placed.pos.set(a.id, { col, row });
    placed.next.set(a.id, col + 1);
    placed.rows = row + 1;
  }
  const items = flow.nodes.filter((n) => !placed.pos.has(n.id)).sort(byTime);
  for (const n of items) {
    let owner = n.agent_id ? `agent:${n.agent_id}` : "start";
    if (!placed.pos.has(owner)) owner = placed.pos.has("start") ? "start" : owner;
    const lane = placed.pos.get(owner);
    if (!lane) {
      placed.pos.set(n.id, { col: 1, row: placed.rows });
      placed.rows += 1;
      continue;
    }
    const col = placed.next.get(owner) ?? lane.col + 1;
    placed.pos.set(n.id, { col, row: lane.row });
    placed.next.set(owner, col + 1);
  }
}

function layout(flow: Flow, selected: string | null, placed: Placement, focus: string | null = null): Layout {
  place(flow, placed);
  const ids = new Set(flow.nodes.map((n) => n.id));
  const edges = flow.edges.filter((e) => ids.has(e.source) && ids.has(e.target));
  // Hover or select a card: its own links stay bright, the rest of the graph steps back.
  const near = new Set<string>();
  if (focus) {
    near.add(focus);
    for (const e of edges) {
      if (e.source === focus) near.add(e.target);
      if (e.target === focus) near.add(e.source);
    }
  }
  let maxCol = 0;
  let maxRow = 0;
  const nodes = flow.nodes.map((n) => {
    const p = placed.pos.get(n.id) ?? { col: 0, row: 0 };
    maxCol = Math.max(maxCol, p.col);
    maxRow = Math.max(maxRow, p.row);
    return {
      id: n.id,
      type: "card",
      width: NODE_W,
      height: NODE_H,
      position: { x: 20 + p.col * COL_W, y: 20 + p.row * ROW_H },
      zIndex: 1,
      data: { node: n, selected: n.id === selected, dim: !!focus && !near.has(n.id) },
    };
  });
  const width = 40 + maxCol * COL_W + NODE_W;
  // Lane bands: one per row, tinted with the role colour of the agent that owns it.
  const owner = new Map<number, FlowNode>();
  for (const n of flow.nodes) {
    const p = placed.pos.get(n.id);
    if (p && (n.type === "goal" || n.type === "intent") && !owner.has(p.row)) owner.set(p.row, n);
  }
  const lanes: Node[] = Array.from({ length: maxRow + 1 }, (_, row) => {
    const a = owner.get(row);
    return {
      id: `lane:${row}`,
      type: "lane",
      position: { x: 8, y: 16 + row * ROW_H },
      data: { w: width - 16, odd: row % 2 === 1, color: a?.role ? roleStyle(a.role).hex : undefined },
      selectable: false,
      draggable: false,
      focusable: false,
      zIndex: -1,
    };
  });
  return {
    width,
    height: 40 + maxRow * ROW_H + NODE_H,
    nodes: [...(lanes as Node<CardData>[]), ...nodes],
    edges: edges.map((e) => {
      const s = EDGE_STYLE[e.kind];
      const lit = !focus || (near.has(e.source) && near.has(e.target) && (e.source === focus || e.target === focus));
      return {
        id: e.id,
        source: e.source,
        target: e.target,
        type: "smoothstep",
        animated: s.animated,
        label: e.label,
        labelStyle: { fill: "#cbd5e1", fontSize: 10 },
        labelBgStyle: { fill: "#05070a" },
        pathOptions: { borderRadius: 14 },
        zIndex: lit && focus ? 2 : 0,
        style: { stroke: s.color, strokeWidth: lit && focus ? 2.6 : 1.8, strokeDasharray: s.dash, opacity: lit ? 1 : 0.12, transition: "opacity 200ms" },
        markerEnd: { type: MarkerType.ArrowClosed, color: s.color, width: 16, height: 16 },
      };
    }),
  };
}

export function FlowLegend({ mission = false }: { mission?: boolean }) {
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs text-slate-400">
      {mission && (
        <>
          {MISSION_ROLES.map((k) => {
            const r = roleStyle(k);
            return (
              <span key={k} className="inline-flex items-center gap-1 font-medium" style={{ color: r.hex }}>
                <r.icon className="h-3.5 w-3.5" />
                {r.label}
              </span>
            );
          })}
          <span className="mx-1 h-3 w-px bg-line" />
        </>
      )}
      {(Object.keys(NODE_STYLE) as FlowNodeType[]).map((k) => {
        const s = NODE_STYLE[k];
        return (
          <span key={k} className="inline-flex items-center gap-1">
            <s.Icon className="h-3.5 w-3.5" style={{ color: s.color }} />
            {s.label}
          </span>
        );
      })}
      <span className="mx-1 h-3 w-px bg-line" />
      {(Object.keys(EDGE_STYLE) as FlowEdgeKind[]).map((k) => {
        const s = EDGE_STYLE[k];
        return (
          <span key={k} className="inline-flex items-center gap-1.5">
            <svg width="22" height="6" aria-hidden>
              <line x1="0" y1="3" x2="22" y2="3" stroke={s.color} strokeWidth="2" strokeDasharray={s.dash} />
            </svg>
            {s.label}
          </span>
        );
      })}
    </div>
  );
}

export default function AgentFlow({
  flow,
  onOpenFinding,
  onOpenAgent,
}: {
  flow: Flow;
  onOpenFinding: (findingId: string) => void;
  onOpenAgent: (agentId: string) => void;
}) {
  const [selected, setSelected] = useState<string | null>(null);
  const [hovered, setHovered] = useState<string | null>(null);
  const placed = useRef<Placement>(newPlacement(flow.run_id));
  if (placed.current.runId !== flow.run_id) placed.current = newPlacement(flow.run_id);
  const graph = useMemo(() => layout(flow, selected, placed.current, hovered ?? selected), [flow, selected, hovered]);
  const box = useRef<HTMLDivElement>(null);
  const rf = useRef<ReactFlowInstance<Node<CardData>, Edge> | null>(null);
  const newest = useMemo(() => [...flow.nodes].sort(byTime).at(-1) ?? null, [flow]);
  // The view moves only when the operator asks: Fit, Newest, or panning/zooming.
  const goNewest = () => {
    const p = newest && graph.nodes.find((n) => n.id === newest.id);
    if (p && rf.current) void rf.current.setCenter(p.position.x + NODE_W / 2, p.position.y + NODE_H / 2, { zoom: 1, duration: 300 });
  };
  const node = flow.nodes.find((n) => n.id === selected) ?? null;
  const agent = node?.agent_id ? flow.agents.find((a) => a.id === node.agent_id) ?? null : null;

  return (
    <div ref={box} className="relative min-h-[320px] flex-1 overflow-hidden max-lg:min-h-[70dvh] rounded-xl border border-line bg-[#060910]">
      <ReactFlow
        nodes={graph.nodes}
        edges={graph.edges}
        nodeTypes={nodeTypes}
        colorMode="dark"
        onInit={(inst) => {
          rf.current = inst;
          // Fit when it fits; otherwise stay readable and start from the left (the run's start).
          const w = box.current?.clientWidth ?? 1000;
          const h = box.current?.clientHeight ?? 640;
          const zoom = Math.min(1, Math.max(0.8, Math.min((w - 40) / graph.width, (h - 40) / graph.height)));
          const x = graph.width * zoom < w ? (w - graph.width * zoom) / 2 : 10;
          const y = Math.max(10, (h - graph.height * zoom) / 2);
          void inst.setViewport({ x, y, zoom });
        }}
        minZoom={0.15}
        nodesDraggable={false}
        nodesConnectable={false}
        onNodeClick={(_, n) => n.type === "card" && setSelected(n.id)}
        onNodeMouseEnter={(_, n) => n.type === "card" && setHovered(n.id)}
        onNodeMouseLeave={() => setHovered(null)}
        onPaneClick={() => setSelected(null)}
        proOptions={{ hideAttribution: true }}
      >
        <Panel position="top-right" className="flex gap-1.5">
          <button
            type="button"
            onClick={() => void rf.current?.fitView({ padding: 0.08, duration: 300 })}
            className="rounded-md border border-line bg-ink/90 px-2 py-1 text-xs text-slate-300 hover:border-bolt/60 hover:text-white"
          >
            Fit all
          </button>
          <button
            type="button"
            onClick={goNewest}
            disabled={!newest}
            className="rounded-md border border-line bg-ink/90 px-2 py-1 text-xs text-slate-300 hover:border-bolt/60 hover:text-white disabled:opacity-40"
            title="Center on the newest node"
          >
            Newest
          </button>
        </Panel>
        <Background color="#16202e" gap={24} size={1.2} />
        <Controls showInteractive={false} />
        <MiniMap
          className="max-md:!hidden"
          pannable
          zoomable
          maskColor="rgba(5,7,10,0.7)"
          style={{ background: "#0b0f16" }}
          nodeColor={(n) => {
            if (n.type === "lane") return "transparent";
            const d = (n.data as CardData).node;
            if (d.role && (d.type === "goal" || d.type === "intent")) return roleStyle(d.role).hex;
            return d.type === "vuln" && d.severity ? SEV_COLOR[d.severity] : NODE_STYLE[d.type].color;
          }}
        />
      </ReactFlow>
      {node && (
        <NodeDetail
          node={node}
          agent={agent}
          onClose={() => setSelected(null)}
          onOpenFinding={onOpenFinding}
          onOpenAgent={onOpenAgent}
        />
      )}
    </div>
  );
}

function NodeDetail({
  node,
  agent,
  onClose,
  onOpenFinding,
  onOpenAgent,
}: {
  node: FlowNode;
  agent: LiveAgent | null;
  onClose: () => void;
  onOpenFinding: (findingId: string) => void;
  onOpenAgent: (agentId: string) => void;
}) {
  const style = NODE_STYLE[node.type];
  const isAgent = node.type === "goal" || node.type === "intent";
  return (
    <aside className="absolute right-3 top-3 bottom-3 z-10 flex w-[360px] max-w-[calc(100%-1.5rem)] flex-col overflow-hidden rounded-xl border border-line bg-ink/95 shadow-2xl backdrop-blur">
      <div className="flex items-start gap-2 border-b border-line p-4">
        <div className="min-w-0 flex-1">
          <p className="flex items-center gap-1.5 senko-eyebrow" style={{ color: style.color }}>
            <style.Icon className="h-3.5 w-3.5" /> {style.label}
            {node.source === "operator" && <span className="normal-case text-slate-400">· from operator</span>}
          </p>
          <h3 className="mt-1 text-sm font-semibold text-white">{isAgent ? node.agent_name : node.label}</h3>
        </div>
        <button onClick={onClose} className="rounded p-1 text-slate-400 hover:bg-white/5 hover:text-white" aria-label="Close">
          <X className="h-4 w-4" />
        </button>
      </div>
      <div className="flex-1 space-y-4 overflow-y-auto p-4 text-sm">
        {node.type === "vuln" && node.severity && <SeverityBadge severity={node.severity} />}
        <dl className="grid grid-cols-2 gap-x-3 gap-y-2 text-xs">
          {[
            ["Status", node.status],
            ["Agent", !isAgent ? node.agent_name : null],
            ["Agent id", node.agent_id],
            ["Tool calls", isAgent ? agent?.tool_calls : null],
            ["Now running", agent?.current_tool],
            ["Findings", isAgent ? agent?.finding_count : null],
            ["CVSS", node.cvss],
            ["Endpoint", node.endpoint],
            ["Time", node.at ? new Date(node.at).toLocaleString() : null],
          ]
            .filter(([, v]) => v != null && v !== "")
            .map(([k, v]) => (
              <div key={String(k)}>
                <dt className="text-slate-500">{k}</dt>
                <dd className="break-all text-slate-200">{String(v)}</dd>
              </div>
            ))}
        </dl>
        {node.error && <p className="text-xs text-red-300">{node.error}</p>}
        {node.detail && (
          <section>
            <h4 className="mb-1 senko-eyebrow text-bolt">
              {isAgent ? "Task" : node.type === "fact" ? "Report" : "Detail"}
            </h4>
            <pre className="whitespace-pre-wrap break-words rounded-lg border border-line bg-panel p-3 font-sans text-[13px] text-slate-200">
              {node.detail}
            </pre>
          </section>
        )}
        {!!node.items?.length && node.type === "fact" && (
          <section>
            <h4 className="mb-1 senko-eyebrow text-bolt">Observations</h4>
            <ul className="list-disc space-y-1 pl-5 text-[13px] text-slate-300">
              {node.items.map((i, k) => (
                <li key={k}>{i}</li>
              ))}
            </ul>
          </section>
        )}
        {isAgent && agent?.last_message && (
          <section>
            <h4 className="mb-1 senko-eyebrow text-bolt">Last said</h4>
            <p className="whitespace-pre-wrap text-[13px] text-slate-300">{agent.last_message}</p>
          </section>
        )}
      </div>
      <div className="flex gap-2 border-t border-line p-3">
        {node.type === "vuln" && node.finding_id && (
          <Button onClick={() => onOpenFinding(node.finding_id!)}>
            <Bug className="h-4 w-4" /> Open finding
          </Button>
        )}
        {node.agent_id && (
          <Button kind={node.type === "vuln" ? "ghost" : "primary"} onClick={() => onOpenAgent(node.agent_id!)}>
            <MessageSquareText className="h-4 w-4" /> Live transcript
          </Button>
        )}
      </div>
    </aside>
  );
}
