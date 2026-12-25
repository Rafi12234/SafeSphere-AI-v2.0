"use client";
import { useState } from "react";
import { useMutation,useQuery,useQueryClient } from "@tanstack/react-query";
import { apiClient } from "@/lib/api/client";
import { Button } from "@/components/ui/button";
import { type AnalysisProgress } from "./preparationAction";
import { canLaunch,resultStatus } from "./realAnalysisState";

import { TextTrial } from "./TextTrial";

type Ready={text_only?:boolean;free_trial?:boolean;ready:boolean;can_manage:boolean;monitor_available:boolean;message:string|null};
type Run={free_trial?:boolean;free_hold?:string|null;status:string;can_manage:boolean;draft_reports?:{state:string;queued:number;ready:number;failed:number;skipped:number;cases:{case_id:string;status:string}[]}|null;budget:{cap_usd:string;reserved_usd:string;spent_usd:string}|null};
type Assessment={stage:string;outcome:string;reused:boolean;payload:{
  primary_label:string;labels:string[];severity:string;explanation:string;coverage:string;requires_review:boolean;
  escalation?:{status:string;primary:{primary_label:string;severity:string;explanation:string};stronger?:{primary_label:string;severity:string;explanation:string}};
  evidence_spans?:{start:number;end:number;quote:string}[];
  observations?:{frame_index:number;observation:string;visible_text:string}[];
  media_manifest?:{coverage:string;timestamp_kind:string;asr_status:string;ocr_status?:string;ocr?:{frame_index:number;timestamp_ms:number|null;text:string}[];transcript?:{start_ms:number;end_ms:number;text:string}[];frames:{index:number;timestamp_ms:number|null}[]};
}};
export function RealAnalysisPanel({postId,run,preparing}:{postId:string;run?:AnalysisProgress|null;preparing:boolean}) {
  const qc=useQueryClient();
  const [cap,setCap]=useState("");
  const [confirmed,setConfirmed]=useState(false);
  const [monitor,setMonitor]=useState(false);
  const [stop,setStop]=useState(false);
  const active=run?.status==="active"||run?.status==="paused";
  const ready=useQuery({queryKey:["analysis","ready",postId],queryFn:()=>apiClient<Ready>("/analysis/posts/"+postId+"/readiness"),retry:false,enabled:!active,refetchOnWindowFocus:true});
  const info=useQuery({queryKey:["analysis","run",run?.job_id],queryFn:()=>apiClient<Run>("/analysis/runs/"+run?.job_id),enabled:!!run?.job_id,retry:false,refetchInterval:q=>active||q.state.data?.draft_reports?.state==="awaiting_analysis"||q.state.data?.draft_reports?.state==="preparing"||q.state.data?.draft_reports?.state==="rendering"?5000:false});
  function invalidate(){
    void qc.invalidateQueries({queryKey:["ingestion","selected-status"]});
    void qc.invalidateQueries({queryKey:["analysis"]});
  }
  const free=!!ready.data?.free_trial;
  const launch=useMutation({mutationFn:()=>apiClient("/analysis/posts/"+postId+"/start",{method:"POST",body:JSON.stringify({cap_usd:free?"0":cap,monitor:!free&&monitor&&!!ready.data?.monitor_available,free_content_confirmed:free&&confirmed})}),onSuccess:invalidate});
  const control=useMutation({mutationFn:(action:"pause"|"resume"|"stop")=>apiClient("/analysis/runs/"+run?.job_id+"/control",{method:"POST",body:JSON.stringify({action})}),onSuccess:()=>{setStop(false);invalidate();}});
  return <section className="space-y-2 border-t pt-2" aria-label="Real analysis">
    {info.data?.free_trial&&<p className="text-xs">Scope: saved reviewed comment versions; no new Facebook fetch.</p>}
    {info.data?.free_hold&&<p role="alert" className="text-xs text-destructive">{info.data.free_hold}</p>}
    {run && info.data?.budget && <p className="text-xs">Run spend: ${info.data.budget.spent_usd} · Reserved: ${info.data.budget.reserved_usd} · Cap: ${info.data.budget.cap_usd} USD</p>}
    {active && info.data?.can_manage && <div className="flex flex-wrap gap-2">
      <Button size="sm" variant="outline" disabled={control.isPending||(!run?.budget_approved&&run?.status==="paused")} onClick={()=>control.mutate(run?.status==="paused"?"resume":"pause")}>{run?.status==="paused"?"Resume":"Pause"}</Button>
      <Button size="sm" variant="outline" disabled={control.isPending} onClick={()=>setStop(v=>!v)}>Stop analysis / monitoring</Button>
    </div>}
    {active && stop && <div className="space-y-2 rounded border p-2">
      <p className="text-xs">Stop future analysis and monitoring for this post? Already incurred provider costs remain payable. Saved results are retained under the retention policy.</p>
      <Button size="sm" disabled={control.isPending} onClick={()=>control.mutate("stop")}>Confirm stop</Button>
    </div>}
    {active && !run?.budget_approved && <p role="note" className="text-xs text-muted-foreground">Budget blocked. A workspace operator must approve further spend.</p>}
    {info.data?.draft_reports&&<div className="rounded border p-2 space-y-1 text-xs"><p className="font-medium">Automatic incident draft PDFs</p><p>{info.data.draft_reports.state.replaceAll("_"," ")} · {info.data.draft_reports.ready} ready · {info.data.draft_reports.failed} failed · {info.data.draft_reports.skipped} evidence items skipped</p><p>Drafts are grouped by incident and require human review. Downloading a PDF does not send it.</p><div className="flex gap-3"><a className="underline" href="/cases">View incidents</a><a className="underline" href="/reports">Open reports and download PDF</a></div></div>}
    {!active && ready.data?.ready && ready.data.text_only && !preparing &&
      <TextTrial key={postId} postId={postId} onStarted={invalidate} />}
    {!active && ready.data?.ready && !ready.data.text_only && <form className="space-y-2" onSubmit={event=>{event.preventDefault();if(free?confirmed&&!preparing:canLaunch(true,active,preparing,cap))launch.mutate();}}>
      {free?<label className="text-sm flex items-start gap-2"><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/>I reviewed the stored comment text and media on this controlled Page post; it contains no personal, confidential or sensitive information in the content itself. Analyze only these saved versions using unpaid Gemini. Commenter metadata stays local.</label>:<>
      <label className="text-xs block">Maximum approved run cost (USD)
        <input className="ml-2 rounded border bg-background px-2 py-1" inputMode="decimal" value={cap} onChange={e=>setCap(e.target.value)} placeholder="Enter cap" required/>
      </label>
      <label className="text-xs flex items-center gap-2"><input type="checkbox" checked={monitor&&!!ready.data.monitor_available} disabled={!ready.data.monitor_available} onChange={e=>setMonitor(e.target.checked)}/> Continue monitoring new/edited comments (within cap)</label>
      <p className="text-xs text-muted-foreground">Actual provider usage plus eligible markup is charged. The cap is a spending limit, not a price quote. Coverage depends on available comments and media.</p></>}
      <Button size="sm" disabled={launch.isPending||(free?!confirmed||preparing:!canLaunch(true,active,preparing,cap))}>{launch.isPending?"Starting...":"Start Analysis"}</Button>
    </form>}
    {!active && !ready.data?.ready && <p className="text-xs text-muted-foreground">{ready.isFetching?"Checking analysis readiness…":"Analysis requires an owner, a retention period in Settings, and an enabled provider. Saved comments remain available."}</p>}
    {(launch.error||control.error||info.error||ready.error) && <p role="alert" className="text-xs text-destructive">{(launch.error||control.error||info.error||ready.error)?.message}</p>}
  </section>;
}
export function CommentAssessment({jobId,commentId,version}:{jobId:string;commentId:string;version:number}){
  const [open,setOpen]=useState(false);
  const result=useQuery({queryKey:["analysis","comment",jobId,commentId,version],queryFn:()=>apiClient<{content_version:number;outcome:string;results:Assessment[]}>("/analysis/runs/"+jobId+"/comments/"+commentId),enabled:open,retry:false,gcTime:0,refetchInterval:open?5000:false});
  const current=result.data?.content_version===version?result.data:null;
  return <div className="mt-2 space-y-2">
    <Button size="sm" variant="outline" aria-expanded={open} onClick={()=>setOpen(v=>!v)}>{open?"Hide assessment":"View analysis result"}</Button>
    {open && <>
      {result.isFetching&&!current && <p className="text-xs">Checking current assessment…</p>}
      {result.error && <p role="alert" className="text-xs text-destructive">{result.error.message}</p>}
      {current && <div className="space-y-2">
        <p className="text-xs font-medium">{resultStatus(current.outcome,current.results.length)}</p>
        {current.results.map(item=><div key={item.stage} className="rounded border p-2 text-xs space-y-1">
          <p className="font-medium">{item.stage} · {item.payload.primary_label.replaceAll("_"," ")} · {item.payload.severity}{item.reused?" · reused":""}</p>
          <p>{item.payload.explanation}</p>
          {item.payload.escalation&&<div className="border-l pl-2 space-y-1"><p>Stronger-model review: {item.payload.escalation.status.replaceAll("_"," ")}</p><p>Initial: {item.payload.escalation.primary.primary_label} · {item.payload.escalation.primary.severity} — {item.payload.escalation.primary.explanation}</p>{item.payload.escalation.stronger&&<p>Independent second assessment: {item.payload.escalation.stronger.primary_label} · {item.payload.escalation.stronger.severity} — {item.payload.escalation.stronger.explanation}</p>}</div>}
          <p>{item.payload.coverage} coverage{item.payload.requires_review?" · human review required":""}</p>
          {item.payload.evidence_spans?.map(span=><p key={span.start} className="border-l pl-2 whitespace-pre-wrap">{span.quote}</p>)}
          {item.payload.observations?.map(obs=><p key={obs.frame_index}>Frame {obs.frame_index}: {obs.observation}{obs.visible_text?" · Model-read text (unverified): "+obs.visible_text:""}</p>)}
          {item.payload.media_manifest && <div className="space-y-1">
            <p>Media: {item.payload.media_manifest.timestamp_kind.replaceAll("_"," ")} · Audio transcription: {item.payload.media_manifest.asr_status.replaceAll("_"," ")}</p>
            {item.payload.media_manifest.ocr_status && <p>Independent OCR: {item.payload.media_manifest.ocr_status}</p>}
            {item.payload.media_manifest.ocr?.filter(o=>o.text).map(o=><p key={o.frame_index}>Frame {o.frame_index} · Unverified OCR: {o.text}</p>)}
            {item.payload.media_manifest.transcript?.map((o,i)=><p key={i}>{(o.start_ms/1000).toFixed(1)}–{(o.end_ms/1000).toFixed(1)}s · Unverified speech: {o.text}</p>)}
          </div>}
        </div>)}
        <p className="text-muted-foreground text-xs">Preliminary assessment, not a legal determination.</p>
      </div>}
    </>}
  </div>;
}
