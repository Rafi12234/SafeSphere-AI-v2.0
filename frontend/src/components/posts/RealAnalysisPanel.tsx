"use client";

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, ChevronDown, ChevronUp, FileText, Loader2, Pause, Play, Square } from "lucide-react";
import { apiClient } from "@/lib/api/client";
import { Button } from "@/components/ui/button";
import { analysisTotals, type AnalysisProgress, type AnalysisStageProgress } from "./preparationAction";
import { canLaunch, resultStatus } from "./realAnalysisState";
import { TextTrial } from "./TextTrial";

type Ready = {
  text_only?: boolean;
  free_trial?: boolean;
  ready: boolean;
  can_manage: boolean;
  monitor_available: boolean;
  message: string | null;
};

type Run = {
  free_trial?: boolean;
  free_hold?: string | null;
  worker_status?: "healthy" | "error" | "offline" | null;
  gemini_projects?: { configured: number; available: number; busy: number; cooling_down: number; disabled: number; next_available_seconds: number | null } | null;
  status: string;
  can_manage: boolean;
  draft_reports?: {
    state: string;
    queued: number;
    ready: number;
    failed: number;
    skipped: number;
    cases: { case_id: string; status: string }[];
  } | null;
};

type Assessment = {
  stage: string;
  outcome: string;
  reused: boolean;
  payload: {
    primary_label: string;
    labels: string[];
    severity: string;
    explanation: string;
    coverage: string;
    requires_review: boolean;
    escalation?: {
      status: string;
      primary: { primary_label: string; severity: string; explanation: string };
      stronger?: { primary_label: string; severity: string; explanation: string };
    };
    evidence_spans?: { start: number; end: number; quote: string }[];
    observations?: { frame_index: number; observation: string; visible_text: string }[];
    media_manifest?: {
      coverage: string;
      timestamp_kind: string;
      asr_status: string;
      ocr_status?: string;
      ocr?: { frame_index: number; timestamp_ms: number | null; text: string }[];
      transcript?: { start_ms: number; end_ms: number; text: string }[];
      frames: { index: number; timestamp_ms: number | null }[];
    };
  };
};

const STAGE_LABEL: Record<AnalysisStageProgress["stage"], string> = {
  text: "Text analysis",
  image: "Image analysis",
  gif: "GIF analysis",
  video: "Video analysis",
  fusion: "Evidence fusion",
  unknown_media: "Unsupported media",
};

function providerLabel(provider: string | null) {
  if (provider === "gemini_free") return "Gemini · unpaid trial";
  if (provider === "gemini_paid") return "Gemini · paid";
  if (provider === "openai") return "OpenAI";
  if (provider === "ollama_local") return "Local model";
  if (provider === "safesphere_internal") return "SafeSphere · local";
  return provider || "Provider not available";
}

function stageState(stage: AnalysisStageProgress) {
  if (stage.running > 0) return "Worker active";
  if (stage.retry > 0) return "Retry scheduled";
  if (stage.queued > 0) return "Queued";
  if (stage.total > 0 && stage.unavailable === stage.total) return "Unavailable";
  if (stage.total > 0 && stage.failed === stage.total) return "Failed";
  if (stage.total > 0 && stage.partial > 0 && stage.processed === stage.total) return "Needs review";
  if (stage.total > 0 && stage.processed === stage.total) return "Finished";
  return "Waiting";
}

export function RealAnalysisPanel({
  postId,
  run,
  preparing,
}: {
  postId: string;
  run?: AnalysisProgress | null;
  preparing: boolean;
}) {
  const qc = useQueryClient();
  const [cap, setCap] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [monitor, setMonitor] = useState(false);
  const [showOptions, setShowOptions] = useState(false);
  const [showControls, setShowControls] = useState(false);
  const [confirmStop, setConfirmStop] = useState(false);

  const active = run?.status === "active" || run?.status === "paused";
  const ready = useQuery({
    queryKey: ["analysis", "ready", postId],
    queryFn: () => apiClient<Ready>("/analysis/posts/" + postId + "/readiness"),
    retry: false,
    enabled: !active,
    refetchOnWindowFocus: true,
  });
  const info = useQuery({
    queryKey: ["analysis", "run", run?.job_id],
    queryFn: () => apiClient<Run>("/analysis/runs/" + run?.job_id),
    enabled: !!run?.job_id,
    retry: false,
    refetchInterval: query => {
      const reportState = query.state.data?.draft_reports?.state;
      const reportsWorking = reportState === "awaiting_analysis" || reportState === "preparing" || reportState === "rendering";
      return active || reportsWorking ? 5000 : false;
    },
  });

  function invalidate() {
    void qc.invalidateQueries({ queryKey: ["ingestion", "selected-status"] });
    void qc.invalidateQueries({ queryKey: ["analysis"] });
  }

  const free = !!(ready.data?.free_trial ?? info.data?.free_trial);
  const launch = useMutation({
    mutationFn: () => apiClient("/analysis/posts/" + postId + "/start", {
      method: "POST",
      body: JSON.stringify({
        cap_usd: free ? "0" : cap,
        monitor: !free && monitor && !!ready.data?.monitor_available,
        free_content_confirmed: free && confirmed,
      }),
    }),
    onSuccess: invalidate,
  });
  const control = useMutation({
    mutationFn: (action: "pause" | "resume" | "stop") =>
      apiClient("/analysis/runs/" + run?.job_id + "/control", {
        method: "POST",
        body: JSON.stringify({ action }),
      }),
    onSuccess: () => {
      setConfirmStop(false);
      setShowControls(false);
      invalidate();
    },
  });

  const totals = run ? analysisTotals(run) : null;
  const total = totals ? totals.successful + totals.waiting + totals.needsReview : 0;
  const assessed = totals ? totals.successful + totals.needsReview : 0;
  const percent = total > 0 ? Math.min(100, Math.round((assessed / total) * 100)) : null;
  const stages = run?.stages ?? [];
  const activeStages = stages.filter(stage => stage.running > 0);
  const queuedStages = stages.filter(stage => stage.queued > 0 || stage.retry > 0);
  const activityMessage = info.data?.free_hold
    ? info.data.free_hold
    : info.data?.worker_status === "offline"
      ? "The local analysis scheduler is not responding."
      : info.data?.worker_status === "error"
        ? "The scheduler reported an error. Check the backend terminal."
        : activeStages.length
          ? "Active now: " + activeStages.map(stage => STAGE_LABEL[stage.stage]).join(", ") + "."
          : queuedStages.length
            ? free ? "AI tasks are queued. The scheduler will use the next available Gemini project." : "AI tasks are queued for processing."
            : run?.history_status === "pending" || run?.history_status === "running"
              ? "The scheduler is preparing the next saved-comment batch."
              : stages.length === 0 && info.data?.worker_status === "healthy"
                ? "The local scheduler is online; waiting for the first AI stage tasks."
                : stages.length === 0
                  ? "No AI stage tasks have been created yet."
                  : "Waiting for the next processing task.";
  const statusLabel = run?.status === "paused"
    ? "Analysis paused"
    : run?.status === "completed"
      ? "Analysis complete"
      : run?.status === "stopped"
        ? "Analysis stopped"
        : run?.status === "active" && !run.budget_approved
          ? "Waiting for approval"
          : info.data?.worker_status === "offline"
            ? "Worker not detected"
            : info.data?.worker_status === "error"
              ? "Worker needs attention"
              : info.data?.free_hold?.includes("unconfirmed")
                ? "Action needed"
                : info.data?.free_hold
                  ? "Waiting for Gemini"
                  : activeStages.length
                    ? "Processing"
                    : queuedStages.length
                      ? "Queued for AI"
                      : run?.history_status === "pending" || run?.history_status === "running"
                        ? "Preparing batch"
                        : info.data?.worker_status === "healthy"
                          ? "Waiting for batch"
                          : "Analysis in progress";
  const showRunCard = !!run && (active || run.status === "completed" || run.status === "stopped");
  const reportsReady = info.data?.draft_reports?.ready ?? 0;

  return (
    <section className="space-y-3" aria-label="AI analysis">
      {preparing && !active && (
        <div className="ss-panel-enter rounded-xl border bg-card p-4 space-y-2" role="status" aria-live="polite">
          <p className="text-sm font-semibold">Preparing your comments</p>
          <p className="text-sm text-muted-foreground">Your saved comments will be ready for AI analysis shortly.</p>
          <div className="ss-progress-track h-1.5 rounded-full bg-muted">
            <div className="ss-progress-indeterminate h-full rounded-full bg-primary" />
          </div>
        </div>
      )}

      {showRunCard && (
        <div className="ss-panel-enter rounded-xl border bg-card p-4 space-y-4">
          <div className="space-y-3">
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  {active ? (
                    <span className="size-2 shrink-0 rounded-full bg-primary animate-pulse" />
                  ) : run?.status === "completed" ? (
                    <CheckCircle2 className="size-4 shrink-0 text-emerald-500" />
                  ) : (
                    <span className="size-2 shrink-0 rounded-full bg-muted-foreground" />
                  )}
                  <h4 className="text-sm font-semibold">{statusLabel}</h4>
                </div>
                <p className="mt-1 text-sm text-muted-foreground">
                  {run?.status === "completed"
                    ? "The saved comments have finished processing."
                    : run?.status === "paused"
                      ? "Processing is paused. Resume whenever you're ready."
                      : run?.status === "stopped"
                        ? "This analysis run has been stopped."
                        : info.data?.free_hold
                          ? "Waiting for the AI provider before continuing."
                          : "Reviewing saved comments and their attached media."}
                </p>
              </div>
              {percent !== null && (
                <span className="shrink-0 text-sm font-semibold tabular-nums">{percent}%</span>
              )}
            </div>

            {percent !== null && (
              <>
                <div className="ss-progress-track h-2 rounded-full bg-muted">
                  <div
                    className="h-full rounded-full bg-primary transition-[width] duration-700 ease-out"
                    style={{ width: percent + "%" }}
                  />
                </div>
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
                  <span>{assessed.toLocaleString()} of {total.toLocaleString()} comments assessed</span>
                  <span>
                    {totals?.needsReview
                      ? totals.needsReview.toLocaleString() + " need human review"
                      : totals?.waiting
                        ? totals.waiting.toLocaleString() + " remaining"
                        : "All available comments assessed"}
                  </span>
                </div>
              </>
            )}

            {free && info.data?.gemini_projects && (
              <p className="text-xs text-muted-foreground" aria-live="polite">
                Gemini projects: {info.data.gemini_projects.available}/{info.data.gemini_projects.configured} ready · {info.data.gemini_projects.busy} active · {info.data.gemini_projects.cooling_down} cooling down · {info.data.gemini_projects.disabled} unavailable
              </p>
            )}

            {active && total === 0 && (
              <p className="text-xs text-muted-foreground">{activityMessage}</p>
            )}
          </div>

          {run?.status === "active" && info.data?.worker_status === "offline" && (
            <p role="alert" className="rounded-lg border border-destructive/40 bg-destructive/5 px-3 py-2 text-sm">
              The analysis run is saved, but no local scheduler heartbeat was received. Start the backend with
              <code className="mx-1 rounded bg-muted px-1 py-0.5">python -m app.hackathon</code>
              from the backend folder. Starting Uvicorn alone does not execute queued AI tasks.
            </p>
          )}
          {run?.status === "active" && info.data?.worker_status === "error" && (
            <p role="alert" className="rounded-lg border border-destructive/40 bg-destructive/5 px-3 py-2 text-sm">
              The local scheduler is alive but reported a worker error. Check the redacted backend terminal output.
            </p>
          )}
          {info.data?.free_hold && (
            <p role="status" className="rounded-lg bg-muted/50 px-3 py-2 text-sm text-muted-foreground">
              {info.data.free_hold}
            </p>
          )}

          {stages.length > 0 && (
            <div className="space-y-2 border-t pt-3">
              <div className="flex items-center justify-between gap-2">
                <h5 className="text-sm font-semibold">Current batch by stage</h5>
                <span className="text-xs text-muted-foreground">Live task counts</span>
              </div>
              <div className="grid gap-2 sm:grid-cols-2">
                {stages.map(stage => {
                  const stagePercent = stage.total > 0 ? Math.round((stage.processed / stage.total) * 100) : 0;
                  const good = stage.succeeded + stage.reused;
                  return (
                    <div key={stage.stage} className="rounded-lg border p-3 space-y-2">
                      <div className="flex items-start justify-between gap-3">
                        <div className="min-w-0">
                          <p className="text-sm font-medium">{STAGE_LABEL[stage.stage]}</p>
                          <p className="text-xs text-muted-foreground">
                            {stage.model ? (stage.provider ? providerLabel(stage.provider) + " · " + stage.model : stage.model) : providerLabel(stage.provider)}
                          </p>
                        </div>
                        <span className="shrink-0 text-xs font-medium tabular-nums">{stage.processed}/{stage.total}</span>
                      </div>
                      <div className="ss-progress-track h-1.5 rounded-full bg-muted">
                        <div
                          className="h-full rounded-full bg-primary transition-[width] duration-500 ease-out"
                          style={{ width: stagePercent + "%" }}
                        />
                      </div>
                      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 text-xs text-muted-foreground">
                        <span>{stageState(stage)}</span>
                        <span>
                          {stage.running > 0 ? stage.running + " active" : ""}
                          {stage.running > 0 && stage.queued > 0 ? " · " : ""}
                          {stage.queued > 0 ? stage.queued + " queued" : ""}
                          {stage.retry > 0 ? (stage.running > 0 || stage.queued > 0 ? " · " : "") + stage.retry + " retry" : ""}
                        </span>
                      </div>
                      <p className="text-xs text-muted-foreground">
                        Successful {good} · Partial {stage.partial} · Failed {stage.failed} · Unavailable {stage.unavailable}
                      </p>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {reportsReady > 0 && (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg bg-muted/40 p-3">
              <div className="flex items-center gap-2 text-sm">
                <FileText className="size-4 text-primary" />
                <span>{reportsReady} incident {reportsReady === 1 ? "report" : "reports"} ready</span>
              </div>
              <a href="/reports" className="text-sm font-medium text-primary underline-offset-4 hover:underline">
                Open reports
              </a>
            </div>
          )}

          {active && info.data?.can_manage && (
            <div className="border-t pt-3">
              <button
                type="button"
                className="flex w-full items-center justify-between text-sm text-muted-foreground transition-colors hover:text-foreground"
                aria-expanded={showControls}
                onClick={() => setShowControls(value => !value)}
              >
                <span>Manage analysis</span>
                {showControls ? <ChevronUp className="size-4" /> : <ChevronDown className="size-4" />}
              </button>

              {showControls && (
                <div className="ss-panel-enter mt-3 space-y-3">
                  <div className="flex flex-wrap gap-2">
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={control.isPending || (run?.status === "paused" && !run.budget_approved)}
                      onClick={() => control.mutate(run?.status === "paused" ? "resume" : "pause")}
                    >
                      {control.isPending ? <Loader2 className="mr-2 size-3.5 animate-spin" /> :
                        run?.status === "paused" ? <Play className="mr-2 size-3.5" /> : <Pause className="mr-2 size-3.5" />}
                      {run?.status === "paused" ? "Resume" : "Pause"}
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={control.isPending}
                      onClick={() => setConfirmStop(value => !value)}
                    >
                      <Square className="mr-2 size-3.5" />
                      Stop analysis
                    </Button>
                  </div>
                  {confirmStop && (
                    <div className="rounded-lg border p-3 space-y-2">
                      <p className="text-sm">Stop processing new comments? Existing results will be kept.</p>
                      <div className="flex gap-2">
                        <Button size="sm" disabled={control.isPending} onClick={() => control.mutate("stop")}>
                          {control.isPending ? "Stopping…" : "Confirm stop"}
                        </Button>
                        <Button size="sm" variant="ghost" onClick={() => setConfirmStop(false)}>Cancel</Button>
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {!active && !preparing && ready.data?.ready && ready.data.text_only && (
        <TextTrial key={postId} postId={postId} onStarted={invalidate} />
      )}

      {!active && !preparing && ready.data?.ready && !ready.data.text_only && (
        <form
          className="ss-panel-enter rounded-xl border bg-card p-4 space-y-3"
          onSubmit={event => {
            event.preventDefault();
            if (free ? confirmed : canLaunch(true, active, preparing, cap)) launch.mutate();
          }}
        >
          <div>
            <h4 className="text-sm font-semibold">Start AI analysis</h4>
            <p className="mt-1 text-sm text-muted-foreground">
              Analyze the comments and media already saved for this post.
            </p>
          </div>

          {free ? (
            <div className="space-y-2">
              <label className="flex items-start gap-2 text-sm">
                <input
                  type="checkbox"
                  className="mt-1"
                  checked={confirmed}
                  onChange={event => setConfirmed(event.target.checked)}
                />
                <span>I reviewed the saved content and confirm it contains no personal, confidential or sensitive information.</span>
              </label>
              <p className="text-xs text-muted-foreground">
                Unpaid Gemini may use submitted content to improve Google products. Commenter details stay local.
              </p>
            </div>
          ) : (
            <div className="space-y-2">
              <label className="block text-sm">
                Spending limit (USD)
                <input
                  className="mt-1.5 block w-full max-w-xs rounded-lg border bg-background px-3 py-2 text-sm"
                  inputMode="decimal"
                  value={cap}
                  onChange={event => setCap(event.target.value)}
                  placeholder="Enter maximum amount"
                  required
                />
              </label>
              {ready.data.monitor_available && (
                <div>
                  <button
                    type="button"
                    className="text-xs text-muted-foreground underline underline-offset-4"
                    onClick={() => setShowOptions(value => !value)}
                    aria-expanded={showOptions}
                  >
                    {showOptions ? "Hide optional settings" : "Optional settings"}
                  </button>
                  {showOptions && (
                    <label className="mt-2 flex items-start gap-2 text-sm">
                      <input type="checkbox" className="mt-1" checked={monitor} onChange={event => setMonitor(event.target.checked)} />
                      <span>Keep checking for new or edited comments while this run is active.</span>
                    </label>
                  )}
                </div>
              )}
              <p className="text-xs text-muted-foreground">Analysis stops when the spending limit is reached.</p>
            </div>
          )}

          <Button
            size="sm"
            disabled={launch.isPending || (free ? !confirmed : !canLaunch(true, active, preparing, cap))}
          >
            {launch.isPending ? <><Loader2 className="mr-2 size-4 animate-spin" />Starting…</> : "Start analysis"}
          </Button>
        </form>
      )}

      {!active && !preparing && ready.data && !ready.data.ready && (
        <p className="rounded-lg bg-muted/40 px-3 py-2 text-sm text-muted-foreground">
          {ready.data.message || "Analysis is not ready yet. Check the AI provider and workspace settings."}
        </p>
      )}

      {(launch.error || control.error || info.error || ready.error) && (
        <p role="alert" className="text-sm text-destructive">
          {(launch.error || control.error || info.error || ready.error)?.message}
        </p>
      )}
    </section>
  );
}

export function CommentAssessment({ jobId, commentId, version }: { jobId: string; commentId: string; version: number }) {
  const [open, setOpen] = useState(false);
  const result = useQuery({
    queryKey: ["analysis", "comment", jobId, commentId, version],
    queryFn: () => apiClient<{ content_version: number; outcome: string; results: Assessment[] }>(
      "/analysis/runs/" + jobId + "/comments/" + commentId
    ),
    enabled: open,
    retry: false,
    gcTime: 0,
    refetchInterval: open ? 5000 : false,
  });
  const current = result.data?.content_version === version ? result.data : null;

  return (
    <div className="mt-2 space-y-2">
      <Button size="sm" variant="outline" aria-expanded={open} onClick={() => setOpen(value => !value)}>
        {open ? "Hide assessment" : "View analysis result"}
      </Button>
      {open && (
        <div className="ss-panel-enter space-y-2">
          {result.isFetching && !current && <p className="text-xs text-muted-foreground">Loading assessment…</p>}
          {result.error && <p role="alert" className="text-xs text-destructive">{result.error.message}</p>}
          {current && (
            <div className="space-y-2">
              <p className="text-xs font-medium">{resultStatus(current.outcome, current.results.length)}</p>
              {current.results.map(item => (
                <div key={item.stage} className="rounded-lg border p-3 text-xs space-y-2">
                  <p className="font-medium">
                    {item.stage} · {item.payload.primary_label.replaceAll("_", " ")} · {item.payload.severity}
                    {item.reused ? " · reused" : ""}
                  </p>
                  <p>{item.payload.explanation}</p>
                  {item.payload.escalation && (
                    <div className="border-l pl-2 space-y-1">
                      <p>Stronger-model review: {item.payload.escalation.status.replaceAll("_", " ")}</p>
                      <p>Initial: {item.payload.escalation.primary.primary_label} · {item.payload.escalation.primary.severity} — {item.payload.escalation.primary.explanation}</p>
                      {item.payload.escalation.stronger && (
                        <p>Independent second assessment: {item.payload.escalation.stronger.primary_label} · {item.payload.escalation.stronger.severity} — {item.payload.escalation.stronger.explanation}</p>
                      )}
                    </div>
                  )}
                  <p>{item.payload.coverage} coverage{item.payload.requires_review ? " · human review required" : ""}</p>
                  {item.payload.evidence_spans?.map(span => (
                    <p key={span.start} className="border-l pl-2 whitespace-pre-wrap">{span.quote}</p>
                  ))}
                  {item.payload.observations?.map(observation => (
                    <p key={observation.frame_index}>
                      Frame {observation.frame_index}: {observation.observation}
                      {observation.visible_text ? " · Model-read text (unverified): " + observation.visible_text : ""}
                    </p>
                  ))}
                  {item.payload.media_manifest && (
                    <div className="space-y-1">
                      <p>Media: {item.payload.media_manifest.timestamp_kind.replaceAll("_", " ")} · Audio transcription: {item.payload.media_manifest.asr_status.replaceAll("_", " ")}</p>
                      {item.payload.media_manifest.ocr_status && <p>Independent OCR: {item.payload.media_manifest.ocr_status}</p>}
                      {item.payload.media_manifest.ocr?.filter(value => value.text).map(value => (
                        <p key={value.frame_index}>Frame {value.frame_index} · Unverified OCR: {value.text}</p>
                      ))}
                      {item.payload.media_manifest.transcript?.map((value, index) => (
                        <p key={index}>{(value.start_ms / 1000).toFixed(1)}–{(value.end_ms / 1000).toFixed(1)}s · Unverified speech: {value.text}</p>
                      ))}
                    </div>
                  )}
                </div>
              ))}
              <p className="text-xs text-muted-foreground">Preliminary assessment, not a legal determination.</p>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
