"use client";
import {useState,useRef} from "react";
import {useQuery,useQueryClient} from "@tanstack/react-query";
import {AppShell} from "@/components/dashboard/AppShell";
import {Button} from "@/components/ui/button";
import {apiClient} from "@/lib/api/client";
import {useMe} from "@/lib/api/queries";
import {usd,validCap,validPeriod} from "./billingState";
type Agent={agent:string;direct_usd:string;markup_usd:string;actual_usd:string;held_usd:string;metered_events:number;ambiguous:number};
type Summary={currency:string;agents:Agent[];actual_usd:string;held_usd:string;adjustments_usd:string;budget:{cap_usd:string;spent_usd:string;reserved_usd:string;remaining_usd:string}|null;reconciled:boolean;coverage:string;payment_enabled:boolean};
type Event={id:string;execution_id:string;agent:string;stage:string;provider:string;direct_usd:string;markup_usd:string;total_usd:string;created_at:string};
type Statement={kind:string;direct_usd:string;markup_usd:string;actual_usd:string;adjustments_usd:string;subtotal_usd:string;tax_usd:string|null;total_due_usd:string|null;metered_events:number};
type Review={id:string;provider:string;period_start:string;period_end:string;statement_direct_usd:string;recorded_direct_usd:string;difference_usd:string;statement_sha256:string};
type Adjustment={id:string;statement_review_id:string;amount_usd:string;reason:string};
const field="w-full rounded border bg-background p-2";
const names:Record<string,string>={A1:"Text analysis",A2:"Media analysis and fusion",A3:"Incident grouping",A4:"Reports",A5:"Copilot",unclassified:"Other metered calls"};
function OwnerBilling({workspace}:{workspace:string}){
 const qc=useQueryClient();
 const [cursor,setCursor]=useState<string|null>(null),[back,setBack]=useState<(string|null)[]>([]);
 const [start,setStart]=useState(""),[end,setEnd]=useState(""),[period,setPeriod]=useState<{start:string;end:string}|null>(null);
 const [cap,setCap]=useState(""),[reason,setReason]=useState(""),[password,setPassword]=useState(""),[busy,setBusy]=useState(false),[error,setError]=useState(""),[success,setSuccess]=useState("");
 const [provider,setProvider]=useState("openai"),[reported,setReported]=useState(""),[hash,setHash]=useState(""),[reviewNote,setReviewNote]=useState(""),[reviewPassword,setReviewPassword]=useState("");
 const [reviewId,setReviewId]=useState(""),[adjustment,setAdjustment]=useState(""),[direction,setDirection]=useState("credit"),[adjustmentNote,setAdjustmentNote]=useState(""),[adjustmentPassword,setAdjustmentPassword]=useState("");
 const req=useRef<{key:string;id:string}|null>(null);
 const key=["billing",workspace];
 const summary=useQuery({queryKey:[...key,"summary"],queryFn:()=>apiClient<Summary>("/billing/summary"),retry:false,gcTime:0});
 const events=useQuery({queryKey:[...key,"events",cursor],queryFn:()=>apiClient<{items:Event[];next_before:string|null}>("/billing/events"+(cursor?"?before="+cursor:"")),enabled:!!summary.data,retry:false,gcTime:0});
 const review=useQuery({queryKey:[...key,"reviews"],queryFn:()=>apiClient<{statements:Review[];adjustments:Adjustment[]}>("/billing/reviews"),enabled:!!summary.data,retry:false,gcTime:0});
 const statement=useQuery({queryKey:[...key,"statement",period],queryFn:()=>apiClient<Statement>("/billing/statement?start="+period?.start+"&end="+period?.end),enabled:!!period,retry:false,gcTime:0});
 async function submit(path:string,body:Record<string,string>,secret:string,clear:()=>void){
  if(busy)return;setBusy(true);setError("");setSuccess("");
  const k=JSON.stringify([path,body]);if(req.current?.key!==k)req.current={key:k,id:crypto.randomUUID()};
  try{await apiClient(path,{method:"POST",body:JSON.stringify({...body,password:secret,request_id:req.current.id})});req.current=null;clear();setSuccess("Recorded. No external payment was made.");void qc.invalidateQueries({queryKey:key});}
  catch(e){setError(e instanceof Error?e.message:"Request failed");}finally{setBusy(false);}
 }
 const s=summary.data;
 return <div className="space-y-5 max-w-5xl">
  <p className="text-sm text-muted-foreground">Workspace lifetime usage in USD. Actual metered cost and reserved estimates are separate; eligible direct provider costs carry a 30% markup, not a 30% margin. This is a review ledger, not a payable invoice.</p>
  <Button variant="outline" size="sm" onClick={()=>void qc.invalidateQueries({queryKey:key})}>Refresh billing</Button>
  {summary.isLoading&&<p>Loading recorded usage…</p>}{summary.error&&<p role="alert">{summary.error.message}</p>}
  {s&&<>
   <section className="grid sm:grid-cols-2 lg:grid-cols-4 gap-2">
    {[["Actual metered",s.actual_usd],["Held estimates",s.held_usd],["Remaining cap",s.budget?.remaining_usd],["Commercial corrections",s.adjustments_usd]].map(([label,value])=><div className="border rounded-lg p-3 min-w-0" key={label}><p className="text-xs text-muted-foreground">{label}</p><p className="font-semibold break-all">{usd(value)}</p></div>)}
   </section>
   <p className="text-sm" role="status">{s.reconciled?"Recorded execution counters match ledger totals.":"Counter discrepancy — operator reconciliation required."} Provider statements are not independently authenticated.</p>
   <p className="text-xs">{s.coverage}</p>
   <section className="border rounded-lg p-3 space-y-2">
    <h2 className="font-semibold">Agent usage</h2><div className="overflow-x-auto"><table className="w-full text-sm text-left"><thead><tr>{["Agent","Direct","Markup","Actual","Held","Ambiguous"].map(x=><th className="p-2 whitespace-nowrap" key={x}>{x}</th>)}</tr></thead><tbody>{s.agents.map(a=><tr key={a.agent} className="border-t"><th className="p-2 font-medium">{a.agent} · {names[a.agent]}<p className="text-xs font-normal">{a.metered_events} metered allocations/events</p></th><td className="p-2">{usd(a.direct_usd)}</td><td className="p-2">{usd(a.markup_usd)}</td><td className="p-2">{usd(a.actual_usd)}</td><td className="p-2">{usd(a.held_usd)}</td><td className="p-2">{a.ambiguous}</td></tr>)}</tbody></table></div>
   </section>
   <section className="border rounded-lg p-3 space-y-2"><h2 className="font-semibold">Workspace spend cap</h2><p className="text-sm">Approved cap: {usd(s.budget?.cap_usd)}. Increasing a cap is not a payment. Lowering cannot erase actual or held usage.</p>
    <form className="space-y-2" onSubmit={e=>{e.preventDefault();if(!validCap(cap)||!reason.trim()||!password)return;const secret=password;setPassword("");void submit("/billing/cap",{cap_usd:cap,reason:reason.trim()},secret,()=>{setCap("");setReason("");});}}>
     <label className="block text-sm">New USD cap<input className={field} value={cap} onChange={e=>setCap(e.target.value)} inputMode="decimal" required/></label>
     <label className="block text-sm">Reason<input className={field} value={reason} onChange={e=>setReason(e.target.value)} maxLength={500} required/></label>
     <label className="block text-sm">Confirm password<input type="password" autoComplete="current-password" className={field} value={password} onChange={e=>setPassword(e.target.value)} maxLength={256} required/></label>
     <Button size="sm" disabled={busy||!s.reconciled||!validCap(cap)||!reason.trim()||!password}>Confirm cap change</Button>
    </form>
   </section>
   <section className="border rounded-lg p-3 space-y-2"><h2 className="font-semibold">Period review statement</h2>
    <form className="flex flex-wrap gap-2 items-end" onSubmit={e=>{e.preventDefault();if(validPeriod(start,end))setPeriod({start,end});}}>
     <label className="text-sm">UTC start<input className={field} type="date" required value={start} onChange={e=>setStart(e.target.value)}/></label>
     <label className="text-sm">UTC end (exclusive)<input className={field} type="date" required value={end} onChange={e=>setEnd(e.target.value)}/></label>
     <Button size="sm" disabled={!validPeriod(start,end)}>Review period</Button>
    </form>
    {statement.error&&<p role="alert">{statement.error.message}</p>}
    {statement.data&&<div className="text-sm space-y-1"><p>Actual: {usd(statement.data.actual_usd)} · direct {usd(statement.data.direct_usd)} · markup {usd(statement.data.markup_usd)}</p><p>Corrections: {usd(statement.data.adjustments_usd)} · rounded review subtotal {usd(statement.data.subtotal_usd)}</p><p>Tax not reviewed. No amount due or payment option.</p></div>}
   </section>
   <section className="border rounded-lg p-3 space-y-2"><h2 className="font-semibold">Actual metered events</h2>
    {events.error&&<p role="alert">{events.error.message}</p>}
    {events.data?.items.map(e=><div className="border-t py-2 text-sm" key={e.id}><p>{e.agent} · {e.stage} · {e.provider} · {usd(e.total_usd)}</p><p className="text-xs break-all">{new Date(e.created_at).toLocaleString()} · execution {e.execution_id}</p></div>)}
    {events.data?.items.length===0&&<p className="text-sm">No metered events in this page.</p>}
    <div className="flex gap-2"><Button size="sm" variant="outline" disabled={!back.length} onClick={()=>{setCursor(back.at(-1)??null);setBack(back.slice(0,-1));}}>Previous</Button><Button size="sm" variant="outline" disabled={!events.data?.next_before} onClick={()=>{setBack([...back,cursor]);setCursor(events.data?.next_before??null);}}>Next</Button></div>
   </section>
   <details className="border rounded-lg p-3 space-y-3"><summary className="font-semibold">Provider statement reconciliation and corrections</summary>
    <p className="text-xs">Owner-recorded review only. Supply a hash of the independently obtained statement and its workspace-attributable direct amount; no provider credentials or documents are uploaded.</p>
    <form className="space-y-2" onSubmit={e=>{e.preventDefault();if(!validPeriod(start,end)||!validCap(reported)||!/^[a-f0-9]{64}$/.test(hash)||!reviewNote.trim()||!reviewPassword)return;const secret=reviewPassword;setReviewPassword("");void submit("/billing/reviews",{start,end,provider,statement_direct_usd:reported,statement_sha256:hash,note:reviewNote.trim()},secret,()=>{setReported("");setHash("");setReviewNote("");});}}>
     <p className="text-sm">Period selected above: {start||"—"} to {end||"—"} (exclusive)</p>
     <label className="block text-sm">Provider<input className={field} value={provider} onChange={e=>setProvider(e.target.value)} maxLength={64} required/></label>
     <label className="block text-sm">Statement direct USD<input className={field} value={reported} onChange={e=>setReported(e.target.value)} inputMode="decimal" required/></label>
     <label className="block text-sm">Statement SHA-256<input className={field} value={hash} onChange={e=>setHash(e.target.value)} maxLength={64} required/></label>
     <label className="block text-sm">Review note<input className={field} value={reviewNote} onChange={e=>setReviewNote(e.target.value)} maxLength={500} required/></label>
     <label className="block text-sm">Confirm password<input className={field} type="password" autoComplete="current-password" value={reviewPassword} onChange={e=>setReviewPassword(e.target.value)} required/></label>
     <Button size="sm" disabled={busy||!validPeriod(start,end)||!validCap(reported)||!/^[a-f0-9]{64}$/.test(hash)||!reviewNote.trim()||!reviewPassword}>Record statement review</Button>
    </form>
    {review.error&&<p role="alert">{review.error.message}</p>}
    {review.data?.statements.map(x=><div key={x.id} className="border-t py-2 text-sm"><p>{x.provider} · {x.period_start}–{x.period_end} · difference {usd(x.difference_usd)}</p><p className="text-xs">Recorded {usd(x.recorded_direct_usd)} vs statement {usd(x.statement_direct_usd)}</p></div>)}
    {!!review.data?.statements.length&&<form className="space-y-2" onSubmit={e=>{e.preventDefault();if(!reviewId||!validCap(adjustment)||!adjustmentNote.trim()||!adjustmentPassword)return;const secret=adjustmentPassword;setAdjustmentPassword("");void submit("/billing/adjustments",{statement_review_id:reviewId,amount_usd:adjustment,direction,reason:adjustmentNote.trim()},secret,()=>{setAdjustment("");setAdjustmentNote("");});}}>
     <h3 className="font-medium">Append commercial correction</h3>
     <label className="block text-sm">Reviewed statement<select className={field} value={reviewId} onChange={e=>setReviewId(e.target.value)} required><option value="">Select statement</option>{review.data.statements.map(x=><option value={x.id} key={x.id}>{x.provider} · {x.period_start} · {x.id.slice(0,8)}</option>)}</select></label>
     <label className="block text-sm">Direction<select className={field} value={direction} onChange={e=>setDirection(e.target.value)}><option value="credit">Credit</option><option value="debit">Debit</option></select></label>
     <label className="block text-sm">Amount USD<input className={field} value={adjustment} onChange={e=>setAdjustment(e.target.value)} inputMode="decimal" required/></label>
     <label className="block text-sm">Reason<input className={field} value={adjustmentNote} onChange={e=>setAdjustmentNote(e.target.value)} maxLength={500} required/></label>
     <label className="block text-sm">Confirm password<input type="password" autoComplete="current-password" className={field} value={adjustmentPassword} onChange={e=>setAdjustmentPassword(e.target.value)} required/></label>
     <Button size="sm" disabled={busy||!reviewId||!validCap(adjustment)||!adjustmentNote.trim()||!adjustmentPassword}>Record correction</Button>
    </form>}
    {review.data?.adjustments.map(x=><p key={x.id} className="text-sm break-words">{usd(x.amount_usd)} · {x.reason}</p>)}
   </details>
   {error&&<p role="alert" className="text-destructive">{error}</p>}{success&&<p role="status">{success}</p>}
  </>}
 </div>;
}
export default function BillingPage(){
 const me=useMe();
 return <AppShell title="Billing and usage">{me.isLoading?<p>Checking workspace…</p>:me.error?<p role="alert">{me.error.message}</p>:me.data?.role!=="owner"?<p>Billing review is available to workspace owners.</p>:<OwnerBilling key={me.data.workspaceId} workspace={me.data.workspaceId}/>}</AppShell>;
}
