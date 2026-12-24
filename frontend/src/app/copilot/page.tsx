"use client";
import {useState,useRef} from "react";
import {useQuery,useMutation} from "@tanstack/react-query";
import {AppShell} from "@/components/dashboard/AppShell";
import {Button} from "@/components/ui/button";
import {apiClient} from "@/lib/api/client";
import {useConnections} from "@/lib/api/queries";
type Answer={id:string;status:string;mode:string;error_code?:string;focus?:string[];references?:Record<string,unknown>[];limitation?:string;answer?:string};
const topics=[
 {label:"Stored posts",server:"social",tool:"list_posts",fields:[]},
 {label:"Stored comments on a post",server:"social",tool:"list_comments",fields:["post_id"]},
 {label:"Analysis progress",server:"social",tool:"get_analysis_run",fields:["job_id"]},
 {label:"Incident candidates",server:"safety",tool:"get_scan_summary",fields:[]},
 {label:"Evidence cases",server:"safety",tool:"list_cases",fields:[]},
 {label:"Specific case",server:"safety",tool:"get_case",fields:["case_id"]},
 {label:"Report version",server:"safety",tool:"get_report_version",fields:["case_id","report_id"]},
 {label:"Bangladesh public legal sources",server:"policy",tool:"search",fields:["query","as_of","language"]},
];
const field="w-full rounded border bg-background p-2";
function Copilot({pageId}:{pageId:string}){
 const [topic,setTopic]=useState(0),[question,setQuestion]=useState(""),[args,setArgs]=useState<Record<string,string>>({}),[mode,setMode]=useState("local"),[cap,setCap]=useState(""),[turn,setTurn]=useState("");
 const request=useRef<{key:string;id:string}|null>(null);
 const info=useQuery({queryKey:["copilot",pageId,"availability"],queryFn:()=>apiClient<{local:boolean;ai:boolean}>("/copilot/availability"),retry:false,gcTime:0});
 const answer=useQuery({queryKey:["copilot",pageId,turn],queryFn:()=>apiClient<Answer>("/copilot/turns/"+turn),enabled:!!turn,retry:false,gcTime:0,
  refetchInterval:q=>["pending","preparing","submitted"].includes(q.state.data?.status??"")?2500:false});
 const t=topics[topic];
 const history=useQuery({queryKey:["copilot",pageId,"history"],queryFn:()=>apiClient<{items:Answer[]}>("/copilot/turns"),retry:false,gcTime:0});
 const suggest=useMutation({mutationFn:()=>apiClient<{status:string;server?:string;tool?:string;arguments?:Record<string,string>;message?:string}>("/copilot/suggest",{method:"POST",body:JSON.stringify({question:question.trim()})}),onSuccess:v=>{
  if(v.status==="suggested"){const i=topics.findIndex(t=>t.server===v.server&&t.tool===v.tool);if(i>=0){setTopic(i);setArgs(v.arguments??{});}}
 }});
 const busy=["pending","preparing","submitted","ambiguous"].includes(answer.data?.status??"");
 const create=useMutation({mutationFn:()=>{
  const data={server:t.server,tool:t.tool,arguments:Object.fromEntries(t.fields.map(k=>[k,args[k]??""])),question:question.trim(),mode,max_charge_usd:mode==="ai"?cap:"0"};
  const key=JSON.stringify(data);if(request.current?.key!==key)request.current={key,id:crypto.randomUUID()};
  return apiClient<{id:string}>("/copilot/turns",{method:"POST",body:JSON.stringify({...data,request_id:request.current.id})});
 },onSuccess:v=>{request.current=null;setTurn(v.id);void history.refetch();}});
 const allowed=!!info.data&&!busy&&!create.isPending&&!!question.trim()&&t.fields.every(k=>!!args[k]?.trim())&&(mode==="local"||(info.data.ai&&/^\d+(\.\d{1,12})?$/.test(cap)&&Number(cap)>0));
 return <div className="space-y-4 max-w-3xl">
  <p className="text-sm text-muted-foreground">A5 retrieves bounded authorized stored data. Local mode displays grounded references; approved model mode selects relevant references. Neither can approve or send reports.</p>
  {info.error&&<p role="alert">{info.error.message}</p>}
  <form className="space-y-3 border rounded-lg p-4" onSubmit={e=>{e.preventDefault();if(allowed)create.mutate();}}>
   <label className="block text-sm">Topic<select className={field} value={topic} onChange={e=>{setTopic(Number(e.target.value));setArgs({language:"bn"});}}>{topics.map((x,i)=><option key={x.tool} value={i}>{x.label}</option>)}</select></label>
   {t.fields.map(k=><label key={k} className="block text-sm">{k.replaceAll("_"," ")}<input className={field} type={k==="as_of"?"date":"text"} value={args[k]??""} required maxLength={300} onChange={e=>setArgs(old=>({...old,[k]:e.target.value}))}/></label>)}
   <label className="block text-sm">Question<textarea className={field} value={question} maxLength={1200} required onChange={e=>setQuestion(e.target.value)}/></label>
   <Button type="button" size="sm" variant="outline" disabled={!question.trim()||suggest.isPending||busy} onClick={()=>suggest.mutate()}>Suggest read-only context</Button>
   {suggest.data?.message&&<p className="text-xs">{suggest.data.message}</p>}{suggest.error&&<p role="alert">{suggest.error.message}</p>}
   <label className="block text-sm">Mode<select className={field} value={mode} onChange={e=>setMode(e.target.value)}><option value="local">Local — no paid AI</option>{info.data?.ai&&<option value="ai">Approved A5 model</option>}</select></label>
   {mode==="ai"&&<><p className="text-xs">Question and minimized evidence are sent to the approved provider. Do not include secrets.</p><label className="block text-sm">Maximum charge USD<input className={field} value={cap} inputMode="decimal" onChange={e=>setCap(e.target.value)} required/></label></>}
   <Button disabled={!allowed}>Ask copilot</Button>{create.error&&<p role="alert">{create.error.message}</p>}
  </form>
  {!!history.data?.items.length&&<details><summary className="text-sm">Recent retained turns</summary>{history.data.items.map(v=><Button size="sm" variant="outline" key={v.id} onClick={()=>setTurn(v.id)}>{v.status} · {v.id.slice(0,8)}</Button>)}</details>}
  {turn&&<section className="border rounded-lg p-4 space-y-2"><div className="flex justify-between"><h2 className="font-semibold">Current turn</h2><Button size="sm" variant="outline" onClick={()=>void answer.refetch()}>Refresh</Button></div>
   {answer.error&&<p role="alert">{answer.error.message}</p>}
   {answer.data&&<><p className="text-sm">{answer.data.status.replaceAll("_"," ")} · {answer.data.mode}{answer.data.error_code?" · "+answer.data.error_code:""}</p>
    {answer.data.status==="ambiguous"&&<p>Usage confirmation is unresolved. Do not repeat the paid request; operator reconciliation is required.</p>}
    <p className="text-xs break-all">Turn ID: {answer.data.id}</p>
    {answer.data.answer&&<p className="text-sm">{answer.data.answer}</p>}
    {answer.data.focus&&<p className="text-sm">Review focus: {answer.data.focus.join(", ").replaceAll("_"," ")}</p>}
    {answer.data.references?.map((ref,i)=><details className="border rounded p-2" key={i}><summary>Stored reference {i+1}</summary><pre className="whitespace-pre-wrap break-all text-xs">{JSON.stringify(ref,null,2)}</pre></details>)}
    {answer.data.references?.length===0&&<p>No returned evidence references. Insufficient context.</p>}
    {answer.data.limitation&&<p className="text-xs text-muted-foreground">{answer.data.limitation}</p>}</>}
  </section>}
 </div>;
}
export default function CopilotPage(){
 const q=useConnections();const page=q.data?.pages.find(p=>p.selected);
 return <AppShell title="Safety Copilot">{q.isLoading?<p>Checking selected Page…</p>:q.error?<p role="alert">{q.error.message}</p>:!page||page.isDemo?<p>Select an authorized real Page.</p>:<Copilot key={page.id} pageId={page.id}/>}</AppShell>;
}
