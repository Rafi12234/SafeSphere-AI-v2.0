"use client";
import {useState,useRef} from "react";
import {useQuery,useMutation,useQueryClient} from "@tanstack/react-query";
import {apiClient} from "@/lib/api/client";
import {Button} from "@/components/ui/button";
import {ReportDeliveryPanel} from "./ReportDeliveryPanel";
import {ReportRevisionPanel} from "./ReportRevisionPanel";
import {CommentContent,type CommentAttachmentData} from "./CommentContent";
type Case={id:string;title:string;status:string;revision:number;created_at:string};
type Manifest={text:string|null;permalink:string|null;author_display_name:string|null;published_at:string|null;selected_at:string;
 content_version:number;post_caption:string|null;parent_text:string|null;attachment_status:string;
 attachment:{kind:string;sha256:string;mime:string;bytes:number}|null;assessment:{payload:{primary_label:string;severity:string;coverage:string;explanation:string}}};
type Item={id:string;sha256:string;status:string;retention_until:string;source_current:boolean;manifest:Manifest|null};
type Version={id:string;version_number:number;status:string;document_sha256:string;manifest_hash:string;created_at:string};
type Job={id:string;status:string;mode:string;error_code:string|null;report_id:string};
type ReportManifest={title:string;mode:string;as_of:string;policy_status:string;review_note:string;requested_action:string;focus:string[];
 evidence:Item[];citations:{quote:string;source:{title:string;issuer:string;section_label:string;canonical_url:string;version_id:string}}[]};
type Report={id:string;version_number:number;status:string;sha256:string;manifest_hash:string;manifest:ReportManifest;reviews:{metadata:{decision:string;reason:string};created_at:string}[]};
const active=(s:string)=>["pending","submitted","rendering","ambiguous"].includes(s);
function Preview({item,caseId}:{item:Item;caseId:string}){
 const m=item.manifest;
 if(!m)return <p className="text-sm text-muted-foreground">Evidence {item.status.replaceAll("_"," ")} — content withheld.</p>;
 const url="/api/evidence-cases/"+caseId+"/items/"+item.id+"/media";
 const a:CommentAttachmentData|null=m.attachment?{provider_type:m.attachment.kind,media_type:m.attachment.kind,source_url:url,
   preview_url:m.attachment.kind==="video"?null:url,playback_url:m.attachment.kind==="video"?url:null,stored_media:true,
   capture_status:"ready",target_url:null,target_id:null,width:null,height:null}:null;
 return <div className="space-y-2">
   <p className="text-xs text-muted-foreground">Version {m.content_version} · {item.source_current?"Source version current":"Original snapshot; source changed"} · Retained until {new Date(item.retention_until).toLocaleString()}</p>
   <CommentContent message={m.text} attachment={a} permalink={m.permalink} stored/>
   <p className="text-xs">Media: {m.attachment_status} · Available name: {m.author_display_name||"Unknown (not identity verification)"}</p>
   <details className="text-xs"><summary>Context, assessment and integrity</summary>
     <p className="whitespace-pre-wrap break-words">Post context: {m.post_caption||"Unavailable"}</p><p className="whitespace-pre-wrap break-words">Parent: {m.parent_text||"Unavailable"}</p>
     <p>{m.assessment.payload.primary_label} · {m.assessment.payload.severity} · {m.assessment.payload.coverage}</p>
     <p>{m.assessment.payload.explanation}</p><p className="break-all">Snapshot SHA-256: {item.sha256}</p>
     {m.attachment&&<p className="break-all">Binary SHA-256: {m.attachment.sha256}</p>}
   </details>
 </div>;
}
function ReportView({caseId,reportId,revision,manage,latest}:{caseId:string;reportId:string;revision:number;manage:boolean;latest:boolean}){
 const qc=useQueryClient();const [reason,setReason]=useState("");const [decision,setDecision]=useState("reviewed");
 const path="/evidence-cases/"+caseId+"/reports/"+reportId;
 const q=useQuery({queryKey:["evidence-cases","report",caseId,reportId],queryFn:()=>apiClient<Report>(path),gcTime:0,retry:false});
 const report=q.data;
 const change=useMutation({mutationFn:()=>apiClient(path+"/review",{method:"POST",body:JSON.stringify({
   expected_sha256:report?.sha256,expected_manifest_hash:report?.manifest_hash,expected_case_revision:revision,decision,reason})}),
   onSuccess:()=>{setReason("");void qc.invalidateQueries({queryKey:["evidence-cases"]});}});
 if(q.isLoading)return <p>Loading report version…</p>;
 if(q.error)return <p role="alert" className="text-sm text-destructive">{q.error.message}</p>;
 if(!report)return null;
 const m=report.manifest;
 return <article className="border rounded-lg p-3 space-y-2 min-w-0">
   <h4 className="font-semibold">Version {report.version_number} · {report.status==="approved"?"Approved":report.reviews?.[0]?.metadata.decision==="rejected"?"Rejected":report.status.replaceAll("_"," ")}</h4>
   <p className="text-xs text-muted-foreground">Draft for human/legal review; never authorizes delivery.</p>
   <p className="text-sm">{m.evidence.length} snapshots · {m.citations.length} verified passages · {m.mode} preparation · Date {m.as_of}</p>
   <p className="text-xs break-all">PDF SHA-256: {report.sha256}</p>
   <a className="text-sm underline" href={"/api"+path+"/pdf"}>Download exact PDF</a>
   <details open className="text-sm"><summary>Report content</summary>
     <p className="whitespace-pre-wrap break-words">Reviewer note: {m.review_note}</p><p>Requested action: {m.requested_action}</p>
     <p>Review focus: {m.focus.join(", ")}</p>
     <details><summary>Exact selected evidence in this version</summary>{m.evidence.map(i=><div className="border-t py-2" key={i.id}><p className="text-xs">Captured version {i.manifest?.content_version} · snapshot SHA-256 <span className="break-all">{i.sha256}</span></p><p className="whitespace-pre-wrap break-words">{i.manifest?.text||"[No text]"}</p></div>)}</details>
     <p>Legal source status: {m.policy_status.replaceAll("_"," ")}</p>
     {m.citations.map((c,i)=><div key={i} className="border-l pl-2 my-2"><p className="font-medium">{c.source.title} · {c.source.section_label}</p><p className="whitespace-pre-wrap break-words">{c.quote}</p><p className="text-xs break-all">{c.source.canonical_url}</p></div>)}
     {!m.citations.length&&<p>No verified applicable passage; abstain from legal claims.</p>}
   </details>
   {report.reviews?.map((r,i)=><p key={i} className="text-xs">Human review: {r.metadata.decision} — {r.metadata.reason}</p>)}
   {manage&&latest&&report.status==="pending_review"&&<form className="space-y-2" onSubmit={e=>{e.preventDefault();if(reason.trim())change.mutate();}}>
     <label className="block text-sm">Decision <select className="border rounded bg-background" value={decision} onChange={e=>setDecision(e.target.value)}><option value="reviewed">Approve</option><option value="needs_changes">Correct / request new version</option><option value="rejected">Reject (do not send)</option></select></label>
     <textarea aria-label="Report review reason" value={reason} onChange={e=>setReason(e.target.value)} maxLength={1000} required className="w-full rounded border bg-background p-2 text-sm"/>
     <Button size="sm" disabled={!reason.trim()||change.isPending}>Record review</Button>
     {change.error&&<p role="alert" className="text-sm text-destructive">{change.error.message}</p>}
   </form>}
   {manage&&<ReportDeliveryPanel key={"package:"+reportId} caseId={caseId} reportId={reportId} sha256={report.sha256} manifestHash={report.manifest_hash} revision={revision} latest={latest} reviewed={report.status==="approved"}/>}
   {manage&&<ReportRevisionPanel key={reportId} caseId={caseId} reportId={reportId} manifestHash={report.manifest_hash} caseRevision={revision} latest={latest}/>}
 </article>;
}
function CaseDetail({id,manage}:{id:string;manage:boolean}){
 const qc=useQueryClient();const [selected,setSelected]=useState<string[]>([]);const [query,setQuery]=useState("");
 const [asOf,setAsOf]=useState("");const [language,setLanguage]=useState<"bn"|"en">("bn");const [note,setNote]=useState("");
 const [action,setAction]=useState("Request human review");const [mode,setMode]=useState<"local"|"ai">("local");const [cap,setCap]=useState("");
 const [view,setView]=useState<string|null>(null);const [compare,setCompare]=useState<string|null>(null);
 const [before,setBefore]=useState<number|null>(null);const [history,setHistory]=useState<(number|null)[]>([]);
 const request=useRef<{key:string;id:string}|null>(null);
 const path="/evidence-cases/"+id;
 const q=useQuery({queryKey:["evidence-cases","detail",id],queryFn:()=>apiClient<{case:Case;items:Item[]}>(path),gcTime:0,retry:false});
 const reports=useQuery({queryKey:["evidence-cases","reports",id,before],queryFn:()=>apiClient<{versions:Version[];jobs:Job[];a4_available:boolean;next_before:number|null}>(path+"/reports"+(before?"?before="+before:"")),gcTime:0,retry:false,
   refetchInterval:q=>q.state.data?.jobs.some(j=>["pending","submitted","rendering"].includes(j.status))?3000:false});
 const c=q.data?.case;
 const eligible=(q.data?.items??[]).filter(i=>i.status==="available"&&selected.includes(i.id)).map(i=>i.id);
 const create=useMutation({mutationFn:()=>{
   const data={expected_revision:c?.revision,evidence_ids:eligible,as_of:asOf,language,query,review_note:note,requested_action:action,mode,max_charge_usd:mode==="ai"?cap:"0"};
   const key=JSON.stringify(data);if(request.current?.key!==key)request.current={key,id:crypto.randomUUID()};
   return apiClient<{job_id:string}>(path+"/reports",{method:"POST",body:JSON.stringify({...data,request_id:request.current.id})});
 },onSuccess:()=>{request.current=null;setBefore(null);setHistory([]);void qc.invalidateQueries({queryKey:["evidence-cases","reports",id]});}});
 if(q.isLoading)return <p>Loading evidence case…</p>;
 if(q.error)return <p role="alert" className="text-sm text-destructive">{q.error.message}</p>;
 if(!c)return null;
 const busy=reports.data?.jobs.some(j=>active(j.status));
 const canPrepare=c.status!=="closed"&&!busy&&!create.isPending&&eligible.length>0&&eligible.length<=10&&!!asOf&&!!note.trim()&&!!action.trim()&&(mode==="local"||(reports.data?.a4_available&&/^\d+(\.\d{1,12})?$/.test(cap)&&Number(cap)>0));
 return <section className="space-y-3 border rounded-lg p-3">
   <h3 className="font-semibold">{c.title}</h3>
   <p className="text-xs text-muted-foreground">Immutable selected evidence; hashes do not establish guilt or authenticity.</p>
   {q.data?.items.map(i=><div key={i.id} className="border-b pb-3">
     {manage&&i.status==="available"&&<label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={selected.includes(i.id)} disabled={!selected.includes(i.id)&&selected.length>=10} onChange={()=>{
       setSelected(old=>old.includes(i.id)?old.filter(x=>x!==i.id):[...old,i.id]);if(!asOf&&i.manifest?.published_at)setAsOf(i.manifest.published_at.slice(0,10));
     }}/> Include in report</label>}
     <Preview item={i} caseId={id}/>
   </div>)}
   {manage&&reports.data&&<form className="space-y-2" onSubmit={e=>{e.preventDefault();if(canPrepare)create.mutate();}}>
     <h4 className="font-medium">Prepare report ({eligible.length}/10 evidence items)</h4>
     <label className="block text-sm">Incident applicability date <input type="date" required value={asOf} onChange={e=>setAsOf(e.target.value)} className="border rounded bg-background p-1"/></label>
     <label className="block text-sm">Legal source language <select value={language} onChange={e=>setLanguage(e.target.value as "bn"|"en")} className="border rounded bg-background"><option value="bn">বাংলা</option><option value="en">English</option></select></label>
     <input value={query} onChange={e=>setQuery(e.target.value)} maxLength={300} placeholder="Public legal search terms (optional; no personal data)" aria-label="Legal search terms" className="w-full border rounded bg-background p-2 text-sm"/>
     <textarea value={note} onChange={e=>setNote(e.target.value)} required maxLength={2000} placeholder="Your factual review note" aria-label="Reviewer note" className="w-full border rounded bg-background p-2 text-sm"/>
     <textarea value={action} onChange={e=>setAction(e.target.value)} required maxLength={1000} aria-label="Requested action" className="w-full border rounded bg-background p-2 text-sm"/>
     <label className="block text-sm">Preparation <select value={mode} onChange={e=>setMode(e.target.value as "local"|"ai")} className="border rounded bg-background"><option value="local">Local evidence report (no model call)</option>{reports.data.a4_available&&<option value="ai">A4 model-assisted report</option>}</select></label>
     {mode==="ai"&&<label className="block text-sm">Maximum report charge (USD) <input value={cap} onChange={e=>setCap(e.target.value)} inputMode="decimal" required className="border rounded bg-background p-1"/></label>}
     <Button size="sm" disabled={!canPrepare}>Prepare draft report</Button>
     {busy&&<p className="text-xs">A report job is active or requires operator reconciliation.</p>}
     {create.isSuccess&&<p role="status" className="text-xs">Report queued. An enabled report worker must process it.</p>}
     {create.error&&<p role="alert" className="text-sm text-destructive">{create.error.message}</p>}
   </form>}
   <div className="flex justify-between items-center gap-2"><h4 className="font-medium">Report versions</h4><Button size="sm" variant="outline" disabled={reports.isFetching} onClick={()=>void reports.refetch()}>Refresh</Button></div>
   {reports.error&&<p role="alert" className="text-sm text-muted-foreground">{reports.error.message}</p>}
   {reports.data?.jobs.map(j=><p key={j.id} className="text-xs">{j.mode} · {j.status}{j.error_code?" · "+j.error_code.replaceAll("_"," "):""}</p>)}
   <div className="space-y-2">{reports.data?.versions.map(v=><div key={v.id} className="border rounded p-2 flex items-center justify-between gap-2 flex-wrap">
     <p className="text-sm">Version {v.version_number} · {v.status==="approved"?"Internally reviewed":v.status.replaceAll("_"," ")}</p>
     <div className="flex gap-2"><Button size="sm" variant="outline" onClick={()=>{setView(v.id);if(compare===v.id)setCompare(null);}}>Preview</Button>
     <Button size="sm" variant="outline" disabled={!view||view===v.id} onClick={()=>setCompare(v.id)}>Compare</Button></div>
   </div>)}</div>
   <div className="flex gap-2"><Button size="sm" variant="outline" disabled={!history.length} onClick={()=>{setBefore(history.at(-1)??null);setHistory(h=>h.slice(0,-1));}}>Previous versions</Button>
    <Button size="sm" variant="outline" disabled={!reports.data?.next_before} onClick={()=>{setHistory(h=>[...h,before]);setBefore(reports.data?.next_before??null);}}>More versions</Button></div>
   {view&&<div className={compare?"grid md:grid-cols-2 gap-2":"space-y-2"}><ReportView key={view} caseId={id} reportId={view} revision={c.revision} manage={manage} latest={!before&&reports.data?.versions[0]?.id===view}/>
      {compare&&<ReportView key={compare} caseId={id} reportId={compare} revision={c.revision} manage={false} latest={false}/>}</div>}
 </section>;
}
export function EvidenceCasesPanel({pageId,role,selected,onSelect}:{pageId:string;role?:string;selected:string|null;onSelect:(id:string|null)=>void}){
 const [after,setAfter]=useState<string|null>(null);const [history,setHistory]=useState<(string|null)[]>([]);
 const q=useQuery({queryKey:["evidence-cases","list",pageId,after],queryFn:()=>apiClient<{cases:Case[];next_after:string|null}>("/evidence-cases"+(after?"?after="+after:"")),retry:false,gcTime:0});
 return <section className="space-y-3 border-t pt-4">
   <h2 className="text-lg font-semibold">Evidence cases and reports</h2>
   {q.isLoading&&<p>Loading cases…</p>}{q.error&&<p role="alert" className="text-sm text-muted-foreground">{q.error.message}</p>}
   {q.data&&!q.data.cases.length&&<p className="text-sm">No evidence cases yet. Check Cases for incidents or wait for a draft to finish.</p>}
   {q.data?.cases.map(c=><div key={c.id} className="flex justify-between items-center gap-2 border rounded p-2"><p className="text-sm">{c.title}</p><Button size="sm" variant="outline" onClick={()=>onSelect(selected===c.id?null:c.id)}>{selected===c.id?"Close":"Open case"}</Button></div>)}
   <div className="flex gap-2"><Button size="sm" variant="outline" disabled={!history.length} onClick={()=>{setAfter(history.at(-1)??null);setHistory(h=>h.slice(0,-1));}}>Previous</Button><Button size="sm" variant="outline" disabled={!q.data?.next_after} onClick={()=>{setHistory(h=>[...h,after]);setAfter(q.data?.next_after??null);}}>Next</Button></div>
   {selected&&<CaseDetail key={selected} id={selected} manage={role==="owner"||role==="admin"}/>}
 </section>;
}
