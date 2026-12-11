import { BrainCircuit, Crown, ShieldCheck, Swords, UserRound, type LucideIcon } from "lucide-react";

// One place for the names, icons and colours of the mission roles (STEP 7E
// rebrand: Main -> Nexus, Planner -> Cortex, Worker -> Striker, Verifier ->
// Sentinel). Keys are the internal names, which code, the API and the
// database keep. The backend twin is senko/api/names.py.
export interface RoleStyle {
  label: string;
  icon: LucideIcon;
  text: string; // text colour class
  border: string; // border colour class
  hex: string; // the same colour for canvases (Agent flow, minimap)
}

export const ROLE_STYLES: Record<string, RoleStyle> = {
  main: { label: "Nexus", icon: Crown, text: "text-amber-300", border: "border-amber-400/40", hex: "#fbbf24" },
  planner: { label: "Cortex", icon: BrainCircuit, text: "text-bolt-bright", border: "border-bolt/40", hex: "#7df9ff" },
  worker: { label: "Striker", icon: Swords, text: "text-slate-200", border: "border-line", hex: "#cbd5e1" },
  verifier: { label: "Sentinel", icon: ShieldCheck, text: "text-teal-300", border: "border-teal-400/40", hex: "#5eead4" },
  operator: { label: "You", icon: UserRound, text: "text-emerald-300", border: "border-emerald-400/40", hex: "#6ee7b7" },
};

/** Display names of the shared board and of a worker's hand-back. */
export const TERMS = { grid: "Grid", relay: "Relay", strikers: "Strikers" } as const;

/** The roles shown in a mission run's Agent flow legend, in order. */
export const MISSION_ROLES = ["main", "planner", "worker", "verifier"] as const;

export function roleStyle(key: string): RoleStyle {
  return ROLE_STYLES[key] ?? { label: key, icon: BrainCircuit, text: "text-slate-400", border: "border-line", hex: "#94a3b8" };
}
