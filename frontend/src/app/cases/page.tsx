"use client";
import { useState,useRef } from "react";
import { useMutation,useQuery,useQueryClient } from "@tanstack/react-query";
import { AppShell } from "@/components/dashboard/AppShell";
import { Button } from "@/components/ui/button";
import { apiClient } from "@/lib/api/client";
import { useConnections,useMe } from "@/lib/api/queries";
import { CommentContent,type CommentAttachmentData } from "@/components/posts/CommentContent";
import { reviewActions,mayReview,severityLabel } from "@/components/posts/incidentReviewState";
import Link from "next/link";
import { EvidenceCasesPanel } from "@/components/posts/EvidenceCasesPanel";
import { selectable,toggleChoice,canOpenCase,type EvidenceChoice } from "@/components/posts/evidenceSelection";

type Group={id:string;category:string;identity_kind:string;window_start:string;current_count:number;review_state:string;review_version:number;severity_rank:number|null};
type Evidence={comment_id?:string;content_version?:number;result_id?:string;status:string;observed_at?:string;source?:{message:string|null;attachment:CommentAttachmentData|null;permalink:string|null};
 assessment?:{primary_label:string;severity:string;coverage:string;explanation:string;requires_review:boolean;
 evidence_spans?:{start:number;end:number;quote:string}[];observations?:{frame_index:number;observation:string;visible_text:string}[]}};
type Detail={group:Group;evidence:Evidence[];next_after:string|null};
function ReviewDetail({id,role,onCase}:{id:string;role?:string;onCase:(id:string)=>void}) {
  const qc=useQueryClient();
  const [after,setAfter]=useState<string|null>(null);
  const [back,setBack]=useState<(string|null)[]>([]);
  const [state,setState]=useState("");
  const [reason,setReason]=useState("");
  const [choices,setChoices]=useState<EvidenceChoice[]>([]);const [title,setTitle]=useState("");
  const request=useRef<{key:string;id:string}|null>(null);
  const q=useQuery({queryKey:["incidents","detail",id,after],queryFn:()=>apiClient<Detail>("/incidents/"+id+(after?"?after="+encodeURIComponent(after):"")),gcTime:0,retry:false});
  const g=q.data?.group;
  const change=useMutation({mutationFn:()=>apiClient("/incidents/"+id+"/review",{method:"POST",body:JSON.stringify({state,reason,expected_version:g?.review_version})}),onSuccess:()=>{setState("");setReason("");void qc.invalidateQueries({queryKey:["incidents"]});}});
  const create=useMutation({mutationFn:()=>{
    const data={group_id:id,expected_version:g?.review_version,title:title.trim(),items:choices};
    const key=JSON.stringify(data);
    if(request.current?.key!==key)request.current={key,id:crypto.randomUUID()};
    return apiClient<{id:string}>("/evidence-cases",{method:"POST",body:JSON.stringify({...data,request_id:request.current.id})});
  },onSuccess:r=>{setChoices([]);setTitle("");request.current=null;onCase(r.id);void qc.invalidateQueries({queryKey:["evidence-cases"]});}});
  return <section className="rounded-lg border p-4 space-y-3" aria-label="Incident review">
    <h3 className="font-semibold">Review evidence</h3>
    {q.isLoading&&<p>Loading current evidence…</p>}
    {q.error&&<p role="alert" className="text-sm text-destructive">{q.error.message}</p>}
    {g&&<>
      <p className="text-sm">{g.category.replaceAll("_"," ")} · {g.review_state.replaceAll("_"," ")} · revision {g.review_version}</p>
      <p className="text-xs text-muted-foreground">Candidate grouping is an asynchronous moderation signal, not an identification or legal conclusion. Evidence below is checked against the current source.</p>
      <div className="divide-y">
      {q.data?.evidence.map((e,i)=><article key={e.comment_id??i} className="py-3 space-y-2">
        {e.status!=="current"?<p className="text-sm text-muted-foreground">Evidence changed or unavailable — excluded from current assessment.</p>:<>
          {(role==="owner"||role==="admin")&&selectable(e)&&<label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={choices.some(x=>x.comment_id===e.comment_id)}
            onChange={()=>setChoices(x=>toggleChoice(x,{comment_id:e.comment_id,content_version:e.content_version,result_id:e.result_id}))}/> Select as case evidence</label>}
          <p className="text-xs text-muted-foreground">Version {e.content_version} · {e.observed_at?new Date(e.observed_at).toLocaleString():"Unknown time"}</p>
          {e.source&&<CommentContent message={e.source.message} attachment={e.source.attachment} permalink={e.source.permalink} stored />}
          {e.assessment&&<div className="rounded border p-2 space-y-1 text-sm">
            <p className="font-medium">{e.assessment.primary_label.replaceAll("_"," ")} · {e.assessment.severity} · {e.assessment.coverage}</p>
            <p>{e.assessment.explanation}</p>
            {e.assessment.evidence_spans?.map(s=><p key={s.start} className="border-l pl-2">{s.quote}</p>)}
            {e.assessment.observations?.map(s=><p key={s.frame_index}>Frame {s.frame_index}: {s.observation}{s.visible_text?" · Unverified model-read text: "+s.visible_text:""}</p>)}
          </div>}
        </>}
      </article>)}
      </div>
      <div className="flex gap-2">
        <Button size="sm" variant="outline" disabled={!back.length||q.isFetching} onClick={()=>{setAfter(back[back.length-1]??null);setBack(back.slice(0,-1));}}>Previous evidence</Button>
        <Button size="sm" variant="outline" disabled={!q.data?.next_after||q.isFetching} onClick={()=>{setBack([...back,after]);setAfter(q.data?.next_after??null);}}>Next evidence</Button>
      </div>
      {(role==="owner"||role==="admin")&&<div className="border-t pt-3 space-y-2">
        <h4 className="font-medium text-sm">Open an evidence case</h4>
        <p className="text-xs text-muted-foreground">{choices.length}/25 selected. Review the incident first; capture only necessary retained evidence.</p>
        <input className="w-full border rounded bg-background p-2 text-sm" aria-label="Case title" placeholder="Case title" value={title} maxLength={160} onChange={e=>setTitle(e.target.value)}/>
        <Button size="sm" disabled={!canOpenCase(role,g.review_state,choices.length,title)||create.isPending} onClick={()=>create.mutate()}>Create evidence case</Button>
        {create.error&&<p role="alert" className="text-sm text-destructive">{create.error.message}</p>}
      </div>}
      {(role==="owner"||role==="admin")&&<form className="border-t pt-3 space-y-2" onSubmit={e=>{e.preventDefault();if(mayReview(role,g.review_state,state,reason,g.review_version))change.mutate();}}>
        <label className="text-sm block">Review decision <select className="rounded border bg-background p-1 ml-2" value={state} onChange={e=>setState(e.target.value)}><option value="">Select decision</option>{reviewActions(g.review_state).map(s=><option key={s} value={s}>{s.replaceAll("_"," ")}</option>)}</select></label>
        <label className="text-sm block">Reason / correction note<textarea className="w-full rounded border bg-background p-2 mt-1" maxLength={1000} value={reason} onChange={e=>setReason(e.target.value)} required/></label>
        <p className="text-xs text-muted-foreground">This records your human review. It does not alter original AI evidence, send a report or take action against an account.</p>
        <Button size="sm" disabled={change.isPending||!mayReview(role,g.review_state,state,reason,g.review_version)}>Save review decision</Button>
        {change.error&&<p role="alert" className="text-sm text-destructive">{change.error.message}</p>}
      </form>}
    </>}
  </section>;
}

function RealCases({pageId,role}:{pageId:string;role?:string}){
  const [after,setAfter]=useState<string|null>(null);
  const [back,setBack]=useState<(string|null)[]>([]);
  const [selected,setSelected]=useState<string|null>(null);
  const [caseId,setCaseId]=useState<string|null>(null);
  const q=useQuery({queryKey:["incidents","groups",pageId,after],queryFn:()=>apiClient<{enabled:boolean;groups:Group[];next_after:string|null}>("/incidents"+(after?"?after="+encodeURIComponent(after):"")),retry:false,gcTime:0,refetchOnWindowFocus:true});
  return <div className="space-y-3">
    <div className="flex justify-between items-center gap-2"><h2 className="text-lg font-semibold">Incident candidates</h2><Button size="sm" variant="outline" onClick={()=>void q.refetch()} disabled={q.isFetching}>Refresh</Button></div>
    <p className="text-xs text-muted-foreground">Groups use authorized Page-local provider identifiers only. Unknown identities stay separate. Counts are projected and may await source revalidation.</p>
    {q.isLoading&&<p>Loading incidents…</p>}
    {q.error&&<p role="alert" className="text-sm text-destructive">{q.error.message}</p>}
    {q.data&&!q.data.enabled&&<p>Real incident review is disabled. No fictional findings are shown here.</p>}
    {q.data?.enabled&&!q.data.groups.length&&<p>No projected real incident candidates on this page.</p>}
    <div className="space-y-2">{q.data?.groups.map(g=><div key={g.id} className="rounded-lg border p-3 space-y-1">
      <div className="flex flex-wrap justify-between items-center gap-2"><p className="font-medium text-sm">{g.category.replaceAll("_"," ")} · {severityLabel(g.severity_rank)}</p>
      <Button size="sm" variant="outline" onClick={()=>setSelected(selected===g.id?null:g.id)}>{selected===g.id?"Close review":"Review"}</Button></div>
      <p className="text-xs text-muted-foreground">{g.current_count} projected comment(s) · {g.identity_kind==="scoped_provider_author"?"Same scoped provider author":"Individual candidate"} · Week of {g.window_start}</p>
      <p className="text-xs">Review state: {g.review_state.replaceAll("_"," ")}</p>
      {selected===g.id&&<ReviewDetail key={g.id} id={g.id} role={role} onCase={setCaseId}/>}
    </div>)}</div>
    <div className="flex gap-2">
      <Button size="sm" variant="outline" disabled={!back.length||q.isFetching} onClick={()=>{setSelected(null);setAfter(back[back.length-1]??null);setBack(back.slice(0,-1));}}>Previous</Button>
      <Button size="sm" variant="outline" disabled={!q.data?.next_after||q.isFetching} onClick={()=>{setSelected(null);setBack([...back,after]);setAfter(q.data?.next_after??null);}}>Next</Button>
    </div>
    <EvidenceCasesPanel pageId={pageId} role={role} selected={caseId} onSelect={setCaseId}/>
  </div>;
}

export default function CasesPage(){
  const connections=useConnections();const me=useMe();
  const selected=connections.data?.pages.find(p=>p.selected);
  return <AppShell title="Incident Review">
    {connections.isLoading?<p>Checking selected Page…</p>:connections.error?<p role="alert">{connections.error.message}</p>:!selected?<p>Select an authorized Page first.</p>:selected.isDemo?<div className="space-y-2"><p>This is a fictional demo Page. Real incident review is separate.</p><Link href="/scans" className="underline">View stored fictional demo scans</Link></div>:<RealCases key={selected.id} pageId={selected.id} role={me.data?.role}/>}
  </AppShell>;
}
