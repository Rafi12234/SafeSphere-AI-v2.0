"use client";
import {useState} from "react";
import {useQuery,useMutation,useQueryClient} from "@tanstack/react-query";
import {apiClient} from "@/lib/api/client";
import {Button} from "@/components/ui/button";
import {Card,CardHeader,CardTitle,CardContent} from "@/components/ui/card";
type Status={configured:boolean;linked:boolean;notifications?:boolean;pairing?:{id:string;state:string};deliveries?:{kind:string;status:string;created_at:string}[]};
export function TelegramSettings(){
 const qc=useQueryClient();const [link,setLink]=useState(""),[pairId,setPairId]=useState(""),[code,setCode]=useState(""),[notify,setNotify]=useState(false);
 const q=useQuery({queryKey:["telegram","status"],queryFn:()=>apiClient<Status>("/telegram/status"),retry:false,gcTime:0,refetchInterval:v=>v.state.data?.pairing?3000:false});
 const f=useQuery({queryKey:["telegram","feedback"],queryFn:()=>apiClient<{items:{id:string;body:string;created_at:string}[]}>("/telegram/feedback"),enabled:!!q.data?.linked,retry:false,gcTime:0});
 const refresh=()=>void qc.invalidateQueries({queryKey:["telegram"]});
 const pair=useMutation({mutationFn:()=>apiClient<{url:string;pairing_id:string}>("/telegram/pair",{method:"POST"}),onSuccess:v=>{setLink(v.url);setPairId(v.pairing_id);refresh();}});
 const confirm=useMutation({mutationFn:()=>apiClient("/telegram/confirm",{method:"POST",body:JSON.stringify({pairing_id:pairId||q.data?.pairing?.id,code,notifications:notify})}),onSuccess:()=>{setLink("");setPairId("");setCode("");refresh();}});
 const unlink=useMutation({mutationFn:()=>apiClient("/telegram/unlink",{method:"POST"}),onSuccess:refresh});
 const pref=useMutation({mutationFn:(notifications:boolean)=>apiClient("/telegram/preferences",{method:"POST",body:JSON.stringify({notifications})}),onSuccess:refresh});
 return <Card className="border bg-card"><CardHeader><CardTitle className="text-base">Telegram</CardTitle></CardHeader><CardContent className="space-y-3">
  <p className="text-sm text-muted-foreground">Private notifications and report feedback only. Final report delivery approval stays in SafeSphere.</p>
  {q.isLoading&&<p>Checking Telegram…</p>}{q.error&&<p role="alert">{q.error.message}</p>}
  {q.data&&!q.data.configured&&<><p className="text-sm">Telegram is not configured by the server operator.</p><Button variant="outline" size="sm" onClick={()=>unlink.mutate()} disabled={unlink.isPending}>Revoke any existing Telegram binding</Button></>}
  {q.data?.configured&&!q.data.linked&&<>
   <Button size="sm" variant="outline" onClick={()=>pair.mutate()} disabled={pair.isPending}>Create secure linking code</Button>
   {link&&<a className="block underline text-sm" href={link} target="_blank" rel="noopener noreferrer">Open Telegram bot (expires in 5 minutes)</a>}
   {(pairId||q.data.pairing)&&<form className="space-y-2" onSubmit={e=>{e.preventDefault();if(/^\d{8}$/.test(code))confirm.mutate();}}>
    <p className="text-xs">Start the bot in a private chat. Enter the eight-digit code received there. Do not share it.</p>
    <label className="block text-sm">Linking code<input className="w-full border rounded bg-background p-2" inputMode="numeric" maxLength={8} value={code} onChange={e=>setCode(e.target.value)} required/></label>
    <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={notify} onChange={e=>setNotify(e.target.checked)}/>Opt in to minimal notifications</label>
    <Button size="sm" disabled={!/^\d{8}$/.test(code)||confirm.isPending}>Confirm account link</Button>
   </form>}
  </>}
  {q.data?.linked&&<>
   <p className="text-sm font-medium">Telegram private chat linked</p>
   <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={!!q.data.notifications} disabled={pref.isPending} onChange={e=>pref.mutate(e.target.checked)}/>Automatic notifications</label>
   <Button size="sm" variant="destructive" onClick={()=>unlink.mutate()} disabled={unlink.isPending}>Unlink Telegram</Button>
   <details><summary className="text-sm">Recent delivery status</summary>{q.data.deliveries?.map((d,i)=><p className="text-xs" key={i}>{d.kind} · {d.status} · {new Date(d.created_at).toLocaleString()}</p>)}</details>
   <details><summary className="text-sm">Recent Telegram revision feedback</summary>{f.data?.items.map(x=><p className="text-sm break-words whitespace-pre-wrap border-t py-2" key={x.id}>{x.body}</p>)}{f.error&&<p role="alert">{f.error.message}</p>}</details>
  </>}
  {(pair.error||confirm.error||unlink.error||pref.error)&&<p role="alert" className="text-sm text-destructive">{(pair.error||confirm.error||unlink.error||pref.error)?.message}</p>}
 </CardContent></Card>;
}
