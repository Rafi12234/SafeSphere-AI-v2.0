"use client";
import {useState} from "react";
import {useQuery,useQueryClient} from "@tanstack/react-query";
import {apiClient} from "@/lib/api/client";
import {Button} from "@/components/ui/button";
import {Card,CardHeader,CardTitle,CardContent} from "@/components/ui/card";
type Page={id:string;name:string;status:string};
type Inventory={dependency_present:Record<string,boolean>;operator_review_required:boolean;provider_erasure_verified:boolean;backup_erasure_verified:boolean;policy:string};
type Status={retention_days:number|null;automatic_purge:boolean;stored_comments:number;retention_review_due:number;requests:{id:string;status:string}[]};
const field="w-full border rounded bg-background p-2";
function Review({id}:{id:string}){
 const qc=useQueryClient();
 const [days,setDays]=useState(""),[password,setPassword]=useState(""),[deletePassword,setDeletePassword]=useState(""),[consent,setConsent]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState(""),[message,setMessage]=useState("");
 const key=["privacy",id],root="/lifecycle/connections/"+id;
 const q=useQuery({queryKey:[...key,"inventory"],queryFn:()=>apiClient<Inventory>(root+"/deletion-review"),retry:false,gcTime:0});
 const state=useQuery({queryKey:[...key,"status"],queryFn:()=>apiClient<Status>(root),enabled:!!q.data,retry:false,gcTime:0});
 async function write(path:string,method:string,body:Record<string,unknown>,success:string){
  if(busy)return;setBusy(true);setError("");setMessage("");
  try{await apiClient(root+path,{method,body:JSON.stringify(body)});setMessage(success);void qc.invalidateQueries({queryKey:key});void qc.invalidateQueries({queryKey:["facebook","connection"]});}
  catch(e){setError(e instanceof Error?e.message:"Request failed");}
  finally{setBusy(false);}
 }
 return <div className="space-y-3">
  {q.error&&<p role="alert">{q.error.message}</p>}{state.error&&<p role="alert">{state.error.message}</p>}
  {q.data&&<><p className="text-sm">{q.data.policy}</p><p className="text-sm">{q.data.operator_review_required?"Operator review required before deletion.":"No modern dependency found; existing local purge checks still apply."}</p>
    {Object.entries(q.data.dependency_present).filter(([,v])=>v).map(([k])=><p className="text-xs" key={k}>{k.replaceAll("_"," ")} present</p>)}
    <p className="text-xs">Provider and backup erasure are not verified.</p></>}
  {state.data&&<><p className="text-sm">Current retention: {state.data.retention_days??"not configured"} days. Stored comments: {state.data.stored_comments}; review due: {state.data.retention_review_due}.</p>
   <form className="space-y-2" onSubmit={e=>{e.preventDefault();if(!/^\d{1,3}$/.test(days)||Number(days)<1||Number(days)>365||!password)return;const secret=password;setPassword("");void write("/retention","PUT",{days:Number(days),password:secret},"Retention review policy updated. No automatic purge.");}}>
    <label className="block text-sm">Retention review days<input className={field} type="number" min={1} max={365} required value={days} onChange={e=>setDays(e.target.value)}/></label>
    <label className="block text-sm">Confirm password<input className={field} type="password" autoComplete="current-password" required value={password} onChange={e=>setPassword(e.target.value)}/></label>
    <Button size="sm" disabled={busy||!password||!/^\d{1,3}$/.test(days)||Number(days)<1||Number(days)>365}>Set retention review</Button>
   </form>
   <form className="space-y-2 border-t pt-3" onSubmit={e=>{e.preventDefault();if(!consent||!deletePassword)return;const secret=deletePassword;setDeletePassword("");setConsent(false);void write("/deletion-requests","POST",{password:secret},"Deletion requested and local Page access revoked. Data has not been deleted.");}}>
    <label className="flex gap-2 items-start text-sm"><input type="checkbox" checked={consent} onChange={e=>setConsent(e.target.checked)}/>Disconnect this Page and request reviewed deletion. This does not immediately erase data or submit a request to Meta.</label>
    <label className="block text-sm">Confirm password<input className={field} type="password" autoComplete="current-password" required value={deletePassword} onChange={e=>setDeletePassword(e.target.value)}/></label>
    <Button size="sm" variant="destructive" disabled={busy||!consent||!deletePassword}>Request deletion review</Button>
   </form>
   {state.data.requests.map(x=><p className="text-xs break-all" key={x.id}>Deletion request {x.id} · {x.status.replaceAll("_"," ")}</p>)}
  </>}
  {error&&<p role="alert" className="text-destructive">{error}</p>}{message&&<p role="status">{message}</p>}
 </div>;
}
export function PrivacySettings({pages}:{pages:Page[]}){
 const [id,setId]=useState("");
 return <Card className="border bg-card"><CardHeader><CardTitle className="text-base">Privacy and retention review</CardTitle></CardHeader><CardContent className="space-y-3">
  <label className="block text-sm">Real Page<select className={field} value={id} onChange={e=>setId(e.target.value)}><option value="">Select Page</option>{pages.map(p=><option key={p.id} value={p.id}>{p.name} · {p.status}</option>)}</select></label>
  {pages.some(p=>p.id===id)&&<Review key={id} id={id}/>}
 </CardContent></Card>;
}
