"use client";
import { useEffect, useState } from "react";
import { apiClient } from "@/lib/api/client";
import { Button } from "@/components/ui/button";
import { Card,CardContent,CardHeader,CardTitle,CardDescription } from "@/components/ui/card";
type Status={enabled:boolean;model:string;paid_route_selected?:boolean};
type Stage="text"|"image"|"gif"|"video"|"report"|"copilot";
type Result={stage:Stage;model_version:string;outcome:string;result:unknown;usage:Record<string,number>};
export function GeminiHackathonDemo(){
  const [status,setStatus]=useState<Status|null>(null);
  const [stage,setStage]=useState<Stage>("text");
  const [confirm,setConfirm]=useState(false);
  const [busy,setBusy]=useState(false);
  const [result,setResult]=useState<Result|null>(null);
  const [error,setError]=useState("");
  useEffect(()=>{let active=true;apiClient<Status>("/hackathon/status").then(s=>{if(active)setStatus(s)}).catch(()=>{});return()=>{active=false}},[]);
  if(!status||status.paid_route_selected)return null;
  async function run(){
    setBusy(true);setError("");setResult(null);
    try{setResult(await apiClient<Result>("/hackathon/gemini",{method:"POST",body:JSON.stringify({stage,confirm_unbilled_project:confirm})}));}
    catch(e){setError(e instanceof Error?e.message:"Sample unavailable");}
    finally{setBusy(false);}
  }
  return <Card><CardHeader><CardTitle>Live Gemini — synthetic sample</CardTitle>
    <CardDescription>Actual Gemini response on built-in fictional inputs. Real Facebook comments and media are not sent to unpaid Gemini. This is not a real Page scan or legal finding.</CardDescription>
    </CardHeader><CardContent className="space-y-3">
    <p className="text-sm">Model: {status.model}</p>
    <label className="block text-sm">Sample type
      <select aria-label="Sample type" className="ml-2 rounded border bg-background p-2" value={stage} disabled={busy} onChange={e=>{setStage(e.target.value as Stage);setResult(null);setError("")}}>
        {(["text","image","gif","video","report","copilot"] as Stage[]).map(s=><option key={s} value={s}>{s}</option>)}
      </select></label>
    <label className="flex items-start gap-2 text-sm"><input type="checkbox" checked={confirm} disabled={busy} onChange={e=>setConfirm(e.target.checked)}/> I confirm the keys belong to one unbilled project and this is a synthetic sample.</label>
    <Button disabled={!status.enabled||!confirm||busy} onClick={run}>{busy?"Analyzing sample…":"Analyze sample with Gemini"}</Button>
    {!status.enabled&&<p className="text-sm text-muted-foreground">Configure GEMINI_API_KEY in the backend.</p>}
    {error&&<p role="alert" className="text-sm text-destructive">{error}</p>}
    {result&&<div aria-live="polite" className="space-y-2"><p className="text-sm font-medium">Synthetic {result.stage} • {result.model_version} • {result.outcome}</p>
      <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-words rounded border p-3 text-xs">{JSON.stringify({result:result.result,usage:result.usage},null,2)}</pre></div>}
    </CardContent></Card>;
}
