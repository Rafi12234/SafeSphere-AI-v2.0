// Durable, read-only stage counters from the analysis worker queue.
export type AnalysisStageProgress = {
  stage: "text" | "image" | "gif" | "video" | "fusion" | "unknown_media";
  provider: string | null;
  model: string | null;
  total: number;
  processed: number;
  succeeded: number;
  reused: number;
  partial: number;
  failed: number;
  unavailable: number;
  running: number;
  queued: number;
  retry: number;
};

// Transitional preparation and read-only real-run progress. No synthetic or fake AI.
export type AnalysisProgress = {
  job_id: string;
  status: "active" | "paused" | "stopped" | "completed";
  history_status: string;
  monitor_enabled: boolean;
  budget_approved: boolean;
  history_closed: number;
  fresh_closed: number;
  fresh_partial: boolean;
  coverage: "exhausted" | "bounded" | "incomplete" | null;
  pages_fetched: number;
  outcomes: Record<"pending" | "analyzed" | "reused" | "partial" | "failed" | "unavailable" | "stale", number>;
  open_batches: {lane:"history" | "fresh"; page_number:number; member_count:number; pending:number}[];
  stages?: AnalysisStageProgress[];
};
export type PostProgress = {
  saved_unique: number;
  versioned_unique: number;
  available_unique: number;
  provider_reported: number | null;
  statistics_updated_at: string | null;
  by_type: Record<"text"|"image"|"gif"|"video"|"mixed"|"unknown",number>;
  analysis: AnalysisProgress | null;
};
export type PreparationState = {
  post_id: string;
  status: "not_imported" | "pending" | "running" | "retry" | "completed" | "failed" | "cancelled";
  last_success_at: string | null;
  progress?: PostProgress;
};
export type PreparationAction = { postIds: string[]; mode: "history" | "window"; label: string };

export function isActive(status: string) {
  return status === "pending" || status === "running" || status === "retry" || status === "awaiting_analysis";
}
export function runOwnsPost(state?: PreparationState) {
  const status=state?.progress?.analysis?.status;
  return status==="active" || status==="paused";
}
export function canPrepare(state?: PreparationState) {
  return !!state && !isActive(state.status) && !runOwnsPost(state);
}
export function preparationAction(ids: string[], states: PreparationState[], windowEnabled: boolean): PreparationAction | null {
  const selected = new Set(ids);
  const eligible = states.filter(s => selected.has(s.post_id) && canPrepare(s));
  const initial = eligible.filter(s => !s.last_success_at && ["not_imported","failed","cancelled","completed"].includes(s.status));
  if (initial.length) return {postIds: initial.map(s => s.post_id),mode:"history",label:"Prepare comments"};
  const ready = eligible.filter(s => !!s.last_success_at);
  return windowEnabled && ready.length ? {postIds:ready.map(s=>s.post_id),mode:"window",label:"Check for updates"} : null;
}
export function preparationLabel(state?: PreparationState): string {
  if (!state) return "Status unavailable";
  const run=state.progress?.analysis;
  if (run) {
    if (run.status==="stopped") return "Analysis stopped";
    if (run.status==="paused") return "Analysis paused";
    if (run.status==="active" && !run.budget_approved) return "Waiting for budget approval";
    if (run.history_status==="failed" || run.fresh_partial) return "Analysis coverage incomplete";
    if (run.status==="active" && run.monitor_enabled && run.history_status==="completed") return "Monitoring new comments";
    if (run.history_status==="awaiting_analysis") return "Processing current historical batch";
    if (run.status==="completed") return "Initial analysis finished";
    return "Analysis in progress";
  }
  switch (state.status) {
    case "not_imported": return "Ready to prepare";
    case "pending": return "Waiting to retrieve comments";
    case "running": return "Retrieving comments";
    case "retry": return "Waiting to retry";
    case "failed": return "Retrieval incomplete";
    case "cancelled": return "Retrieval stopped";
    case "completed": return state.last_success_at ? "Comments prepared" : "Retrieval finished";
  }
}
export function analysisTotals(run: AnalysisProgress) {
  const o=run.outcomes;
  return { successful:o.analyzed+o.reused, needsReview:o.partial+o.failed+o.unavailable, waiting:o.pending+o.stale };
}
export function pollingInterval(states: (PreparationState & {schedule?: {enabled:boolean}|null})[]) {
  if (states.some(s=>isActive(s.status) || s.progress?.analysis?.open_batches.length)) return 3000;
  if (states.some(s=>s.schedule?.enabled || s.progress?.analysis?.status==="active")) return 15000;
  return false;
}
