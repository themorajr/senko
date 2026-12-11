import { BrainCircuit, Crown, ShieldCheck, Swords, UserRound, type LucideIcon } from "lucide-react";

// One place for the names, icons and colours of the mission roles, so the
// rebrand (STEP 7E) is a change here only. Keys are the internal names.
export interface RoleStyle {
  label: string;
  icon: LucideIcon;
  text: string; // text colour class
  border: string; // border colour class
}

export const ROLE_STYLES: Record<string, RoleStyle> = {
  main: { label: "Main", icon: Crown, text: "text-amber-300", border: "border-amber-400/40" },
  planner: { label: "Planner", icon: BrainCircuit, text: "text-bolt-bright", border: "border-bolt/40" },
  worker: { label: "Worker", icon: Swords, text: "text-slate-200", border: "border-line" },
  verifier: { label: "Verifier", icon: ShieldCheck, text: "text-teal-300", border: "border-teal-400/40" },
  operator: { label: "You", icon: UserRound, text: "text-emerald-300", border: "border-emerald-400/40" },
};

export function roleStyle(key: string): RoleStyle {
  return ROLE_STYLES[key] ?? { label: key, icon: BrainCircuit, text: "text-slate-400", border: "border-line" };
}
