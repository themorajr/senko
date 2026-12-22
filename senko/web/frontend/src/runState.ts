import type { Run } from "./api";

/** Why a run is paused, in words that follow "Paused: ". */
const PAUSE_REASONS: Record<string, string> = {
  operator: "paused by you",
  window: "waiting for the test window",
  extend: "waiting for your answer: extend or finish",
  budget: "90% of the budget is used, waiting for your answer",
};

export function pauseText(run: Pick<Run, "pause_reason">): string {
  return PAUSE_REASONS[run.pause_reason ?? ""] ?? "waiting to be resumed";
}

/** These pauses end with an answer to an open question, not with Resume. */
export const needsAnswer = (run: Pick<Run, "pause_reason">) => run.pause_reason === "extend" || run.pause_reason === "budget";
