"use client";
import {useState,useRef} from "react";
import {useQuery,useMutation,useQueryClient} from "@tanstack/react-query";
import {apiClient} from "@/lib/api/client";
import {Button} from "@/components/ui/button";
type Draft={review_note:string;requested_action:string;language:string;query:string;evidence_ids:string[];as_of:string;mode:string;max_charge_usd:string;needs_manual_condense?:boolean};
type Thread={id:string;revision:number;state:string;messages:{id:string;source:string;body:string}[];suggested:Draft;proposal:Draft|null;proposal_hash:string|null;job:{id:string;status:string;report_id:string;error_code?:string}|null};
const field="w-full rounded border bg-background p-2";
export function ReportRevisionPanel({caseId,reportId,manifestHash,caseRevision,latest}:{caseId:string;reportId:string;manifestHash:string;caseRevision:number;latest:boolean}){
 const qc=useQueryClient();const root="/evidence-cases/"+caseId+"/reports/"+reportId+"/revisions";
 const [thread,setThread]=useState(""),[note,setNote]=useState(""),[feedback,setFeedback]=useState(""),[a5,setA5]=useState(""),[draft,setDraft]=useState<Draft|null>(null);
 const startId=useRef("");const messageId=useRef<{key:string;id:string}|null>(null);
 const list=useQuery({queryKey:["revisions",caseId,reportId],queryFn:()=>apiClient<{items:{id:string;state:string}[]}>(root),retry:false,gcTime:0});
 const detail=useQuery({queryKey:["revisions",caseId,reportId,thread],queryFn:()=>apiClient<Thread>(root+"/"+thread),enabled:!!thread,retry:false,gcTime:0,
  refetchInterval:q=>q.state.data?.job&&["pending","submitted","rendering"].includes(q.state.data.job.status)?3000:false});
 const telegram=useQuery({queryKey:["telegram","revision-feedback",caseId],queryFn:()=>apiClient<{items:{id:string;body:string}[]}>("/telegram/feedback"),retry:false,gcTime:0,enabled:!!thread&&latest});
 const refresh=()=>{void qc.invalidateQueries({queryKey:["revisions",caseId,reportId]});void qc.invalidateQueries({queryKey:["evidence-cases"]});};
 const open=useMutation({mutationFn:()=>{if(!startId.current)startId.current=crypto.randomUUID();return apiClient<{id:string}>(root,{method:"POST",body:JSON.stringify({request_id:startId.current,expected_manifest_hash:manifestHash,expected_case_revision:caseRevision})});},
   onSuccess:v=>{startId.current="";setThread(v.id);setDraft(null);refresh();}});
 const data=detail.data;
 const add=useMutation({mutationFn:(body:{source:string;body?:string;source_ref?:string})=>{
   const payload={...body,expected_revision:data?.revision};const key=JSON.stringify(payload);if(messageId.current?.key!==key)messageId.current={key,id:crypto.randomUUID()};
   return apiClient(root+"/"+thread+"/messages",{method:"POST",body:JSON.stringify({...payload,request_id:messageId.current.id})});
 },onSuccess:()=>{messageId.current=null;setNote("");setFeedback("");setA5("");setDraft(null);refresh();}});
 const propose=useMutation({mutationFn:()=>{const input={...draft};delete input.needs_manual_condense;return apiClient(root+"/"+thread+"/proposal",{method:"POST",body:JSON.stringify({expected_revision:data?.revision,draft:input})});},onSuccess:()=>{setDraft(null);refresh();}});
 const submit=useMutation({mutationFn:()=>apiClient(root+"/"+thread+"/submit",{method:"POST",body:JSON.stringify({expected_revision:data?.revision,expected_proposal_hash:data?.proposal_hash})}),onSuccess:refresh});
 const editable=latest&&!!data&&["open","proposed"].includes(data.state);
 return <details className="border rounded p-2 space-y-2"><summary className="font-medium text-sm">Multi-turn report revision</summary>
  {list.error&&<p role="alert" className="text-xs">{list.error.message}</p>}
  {latest&&list.data&&<Button size="sm" variant="outline" disabled={open.isPending} onClick={()=>open.mutate()}>Start revision thread</Button>}
  {list.data?.items.map(x=><Button key={x.id} size="sm" variant="outline" onClick={()=>{setThread(x.id);setDraft(null);}}>{x.state} · {x.id.slice(0,8)}</Button>)}
  {detail.error&&<p role="alert">{detail.error.message}</p>}
  {data&&<div className="space-y-2"><p className="text-xs">{data.state} · revision {data.revision}</p>
   {data.messages.map(m=><div className="border-l pl-2 text-sm" key={m.id}><p className="text-xs">{m.source} feedback (not verified facts)</p><p className="whitespace-pre-wrap break-words">{m.body}</p></div>)}
   {editable&&<>
    <form className="space-y-2" onSubmit={e=>{e.preventDefault();if(note.trim())add.mutate({source:"web",body:note.trim()});}}>
     <label className="block text-sm">Reviewer feedback<textarea className={field} maxLength={1200} value={note} onChange={e=>setNote(e.target.value)} required/></label>
     <Button size="sm" disabled={!note.trim()||add.isPending}>Add feedback</Button>
    </form>
    {!!telegram.data?.items.length&&<div className="space-y-1"><label className="block text-sm">Telegram feedback<select className={field} value={feedback} onChange={e=>setFeedback(e.target.value)}><option value="">Select received feedback</option>{telegram.data.items.map(f=><option value={f.id} key={f.id}>{f.body.slice(0,100)}</option>)}</select></label><Button size="sm" variant="outline" disabled={!feedback||add.isPending} onClick={()=>add.mutate({source:"telegram",source_ref:feedback})}>Attach selected feedback</Button></div>}
    <label className="block text-sm">Optional ready A5 report-review turn ID<input className={field} value={a5} onChange={e=>setA5(e.target.value)}/></label><Button size="sm" variant="outline" disabled={!a5.trim()||add.isPending} onClick={()=>add.mutate({source:"a5",source_ref:a5.trim()})}>Attach A5 review focus</Button>
    <Button size="sm" variant="outline" disabled={!data.messages.length} onClick={()=>setDraft(data.suggested)}>Prepare editable proposal</Button>
    {draft&&<form className="space-y-2" onSubmit={e=>{e.preventDefault();if(draft.review_note.trim()&&draft.requested_action.trim())propose.mutate();}}>
      {draft.needs_manual_condense&&<p role="alert" className="text-xs">Feedback exceeds the note limit; summarize it manually in the note.</p>}
      <label className="block text-sm">Revised review note<textarea className={field} maxLength={2000} value={draft.review_note} onChange={e=>setDraft({...draft,review_note:e.target.value})} required/></label>
      <label className="block text-sm">Requested action<textarea className={field} maxLength={1000} value={draft.requested_action} onChange={e=>setDraft({...draft,requested_action:e.target.value})} required/></label>
      <label className="block text-sm">Language<select className={field} value={draft.language} onChange={e=>setDraft({...draft,language:e.target.value})}><option value="bn">বাংলা</option><option value="en">English</option></select></label>
      <label className="block text-sm">Public legal terms<input className={field} maxLength={300} value={draft.query} onChange={e=>setDraft({...draft,query:e.target.value})}/></label>
      <p className="text-xs">Same retained evidence and incident date. Local report generation; no paid model or external action.</p>
      <Button size="sm" disabled={propose.isPending||!draft.review_note.trim()||!draft.requested_action.trim()}>Save exact proposal</Button>
    </form>}
   </>}
   {data.proposal&&<div className="space-y-1 border rounded p-2"><p className="font-medium text-sm">Exact proposal</p><p className="whitespace-pre-wrap break-words text-sm">{data.proposal.review_note}</p><p className="text-sm">{data.proposal.requested_action}</p><p className="text-xs break-all">{data.proposal_hash}</p>
    {editable&&data.state==="proposed"&&<Button size="sm" disabled={submit.isPending} onClick={()=>submit.mutate()}>Confirm and queue new draft version</Button>}</div>}
   {data.job&&<p className="text-sm">New report job: {data.job.status}{data.job.error_code?" · "+data.job.error_code:""}. Refresh report versions after completion.</p>}
   <Button size="sm" variant="outline" onClick={()=>{void detail.refetch();refresh();}}>Refresh thread</Button>
  </div>}
  {(open.error||add.error||propose.error||submit.error)&&<p role="alert" className="text-destructive text-sm">{(open.error||add.error||propose.error||submit.error)?.message}</p>}
 </details>;
}
