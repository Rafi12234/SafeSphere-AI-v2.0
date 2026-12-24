import { analysisTotals, type PostProgress } from "./preparationAction";

export function PostProgressSummary({ progress, advanced }: {progress: PostProgress; advanced:boolean}) {
  const run=progress.analysis;
  const totals=run ? analysisTotals(run) : null;
  return <div className="space-y-2 pt-2" aria-label="Post progress">
    <dl className="grid grid-cols-2 sm:grid-cols-3 gap-2 text-xs">
      <div className="rounded-md bg-muted/40 p-2"><dt className="text-muted-foreground">Saved unique</dt><dd className="font-semibold tabular-nums">{progress.saved_unique.toLocaleString()}</dd></div>
      <div className="rounded-md bg-muted/40 p-2"><dt className="text-muted-foreground">Facebook reported</dt><dd className="font-semibold tabular-nums">{progress.provider_reported?.toLocaleString() ?? "Unknown"}</dd></div>
      <div className="rounded-md bg-muted/40 p-2"><dt className="text-muted-foreground">Available locally</dt><dd className="font-semibold tabular-nums">{progress.available_unique.toLocaleString()}</dd></div>
    </dl>
    <p className="text-xs text-muted-foreground">Facebook&apos;s reported total may differ from accessible saved records. This is not a coverage percentage.</p>
    {run && totals ? <div className="space-y-1 border-t pt-2">
      <p className="text-xs font-medium">Analysis status · current versions</p>
      <dl className="grid grid-cols-3 gap-2 text-xs">
        <div><dt className="text-muted-foreground">Analyzed / reused</dt><dd className="font-semibold tabular-nums">{totals.successful.toLocaleString()}</dd></div>
        <div><dt className="text-muted-foreground">Pending / stale</dt><dd className="font-semibold tabular-nums">{totals.waiting.toLocaleString()}</dd></div>
        <div><dt className="text-muted-foreground">Needs review</dt><dd className="font-semibold tabular-nums">{totals.needsReview.toLocaleString()}</dd></div>
      </dl>
      <p className="text-xs text-muted-foreground">{run.history_closed.toLocaleString()} historical batches closed · {run.fresh_closed.toLocaleString()} fresh batches closed</p>
      {run.open_batches.map(batch=><div key={batch.lane} className="space-y-1">
        <p className="text-xs">{batch.lane==="history"?"Historical":"Fresh"} batch {batch.page_number.toLocaleString()} · {batch.member_count-batch.pending} of {batch.member_count} terminal</p>
        {batch.member_count>0 && <progress className="w-full h-2" aria-label={batch.lane+" batch terminal members"} max={batch.member_count} value={batch.member_count-batch.pending}/>}
      </div>)}
      {(run.fresh_partial || run.coverage==="incomplete") && <p role="note" className="text-xs text-amber-700 dark:text-amber-300">Coverage is incomplete. Failed or unavailable items are not successful analysis.</p>}
      <p className="text-xs text-muted-foreground">Open saved comments to inspect current individual assessments. Missing or stale results are not classified as safe.</p>
    </div> : <p className="text-xs text-muted-foreground">No real analysis run. Saved comments are retrieval only.</p>}
    {advanced && <p className="text-xs text-muted-foreground">Versioned: {progress.versioned_unique.toLocaleString()} · {Object.entries(progress.by_type).map(([kind,count])=>kind+": "+count.toLocaleString()).join(" · ")}</p>}
  </div>;
}
