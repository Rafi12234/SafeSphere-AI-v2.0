"""A5 scoped bounded turns; exact reference selection and no autonomous mutation."""
from datetime import datetime,timezone
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID,uuid4
import json
from sqlalchemy import text
from sqlalchemy.orm import Session
from fastapi import HTTPException
from . import mcp_tools,a5_provider,a1_provider,a5_routing
from .ai_costs import amount,calculate,canonical,quantities,_exceeds
from .ai_results import digest
from .posts import _selected_connection
from .processing_queue import _authorized

def dump(v):return json.dumps(v,ensure_ascii=False,allow_nan=False)
def now():return datetime.now(timezone.utc)
def scope(db,row):
    c=_selected_connection(db,row["workspace_id"])
    return bool(_authorized(c,row["workspace_id"]) and c.id==row["connection_id"] and c.retention_days and
        db.execute(text("""SELECT EXISTS(SELECT 1 FROM workspace_memberships m JOIN workspaces w ON w.id=m.workspace_id
            WHERE m.workspace_id=:w AND m.user_id=:a AND m.status='active' AND w.status='active' AND EXISTS(SELECT 1 FROM users u WHERE u.id=m.user_id AND u.is_active))"""),
            {"w":row["workspace_id"],"a":row["actor_user_id"]}).scalar_one())
def lock(db,w):
    db.execute(text("SELECT id FROM workspaces WHERE id=:w FOR UPDATE"),{"w":w})
def status(db,id,value,error=None,*,clear=True):
    db.execute(text("""UPDATE a5_turns SET status=:s,error_code=:e,lease_owner=NULL,lease_until=NULL,
        question=CASE WHEN :clear THEN NULL ELSE question END,updated_at=now() WHERE id=:id"""),{"s":value,"e":error,"id":id,"clear":clear})
def expire(db):
    # Keep financial receipts, purge conversational material after bounded expiry.
    db.execute(text("""UPDATE a5_turns SET question=NULL,arguments='{}'::jsonb,selection=NULL,context_hash=NULL,
        status=CASE WHEN status IN ('submitted','ambiguous') THEN 'ambiguous' ELSE 'expired' END,
        lease_owner=NULL,lease_until=NULL WHERE retention_until<=now() AND status<>'expired'
        AND (status NOT IN ('submitted','ambiguous') OR (lease_until IS NULL OR lease_until<now()))
        AND (question IS NOT NULL OR arguments<>'{}'::jsonb OR selection IS NOT NULL OR status<>'ambiguous')"""))

def enqueue(db,settings,actor,w,c,request):
    lock(db,w)
    row={"workspace_id":w,"connection_id":c,"actor_user_id":actor}
    if not scope(db,row):raise ValueError("Selected Page changed")
    if not settings.ai_copilot_enabled or not settings.ai_mcp_enabled:raise ValueError("Copilot disabled")
    tool=mcp_tools.TOOLS.get(request["server"],{}).get(request["tool"])
    if not tool:raise ValueError("Unknown read-only tool")
    args=tool[0].model_validate(request["arguments"]).model_dump(mode="json")
    request={**request,"arguments":args}
    rh=digest(request)
    old=db.execute(text("""SELECT id,request_hash FROM a5_turns WHERE workspace_id=:w AND connection_id=:c AND actor_user_id=:a AND request_id=:r"""),
        {"w":w,"c":c,"a":actor,"r":request["request_id"]}).mappings().one_or_none()
    if old:
        if old["request_hash"]!=rh:raise ValueError("Request ID already used")
        return old["id"]
    if db.execute(text("""SELECT EXISTS(SELECT 1 FROM a5_turns WHERE workspace_id=:w AND connection_id=:c AND actor_user_id=:a
        AND status IN ('pending','preparing','submitted','ambiguous'))"""),{"w":w,"c":c,"a":actor}).scalar_one():
        raise ValueError("Existing turn active or needs operator reconciliation")
    a=None;cap=Decimal(0)
    if request["mode"]=="ai":
        a=a5_provider.approval(db,w,c,settings);cap=amount(request["max_charge_usd"])
        if not a or cap<=0:raise ValueError("Reviewed A5 route and explicit cap required")
    conn=_selected_connection(db,w)
    ident=db.execute(text("""INSERT INTO a5_turns(workspace_id,connection_id,actor_user_id,request_id,request_hash,server,tool,arguments,
        question,mode,cap_usd,approval_id,transfer_id,price_id,retention_until)
        VALUES(:w,:c,:a,:r,:rh,:server,:tool,CAST(:args AS jsonb),:question,:mode,:cap,:approval,:transfer,:price,
        now()+least(interval '24 hours',make_interval(days=>:days))) RETURNING id"""),
        {"w":w,"c":c,"a":actor,"r":request["request_id"],"rh":rh,"server":request["server"],"tool":request["tool"],"args":dump(args),
        "question":request["question"],"mode":request["mode"],"cap":cap,"approval":a["approval_id"] if a else None,
        "transfer":a["transfer_id"] if a else None,"price":a["price_id"] if a else None,"days":conn.retention_days}).scalar_one()
    db.commit();return ident

# Strip transient verification timestamps for deterministic context fence; retain
# exact content/hash. Data stays in the existing store, not a copied chat archive.
def stable(v):
    if isinstance(v,dict):return {k:stable(x) for k,x in v.items() if k!="verified_at"}
    if isinstance(v,list):return [stable(x) for x in v]
    return v
def cards(data):
    if isinstance(data.get("items"),list):
        return data["items"][:10]
    if isinstance(data.get("citations"),list) and "status" in data and "report_id" not in data and "id" not in data:
        return data["citations"][:10]
    return [data] if data else []
def model_cards(items):
    # Exclude links, IDs and names as keys from the paid input; cap every string
    # and total transport. Tool output remains untrusted even after minimization.
    blocked={"id","comment_id","job_id","post_id","case_id","result_id","provider_comment_id","provider_author_id",
        "author_display_name","canonical_url","permalink","source_url","storage_key","trace_id","evidence_ids"}
    def clean(v,depth=0):
        if depth>6:return None
        if isinstance(v,dict):return {k:clean(x,depth+1) for k,x in v.items() if k not in blocked and not k.endswith("_id") and not k.endswith("_url")}
        if isinstance(v,list):return [clean(x,depth+1) for x in v[:10]]
        if isinstance(v,str):return v[:1000]
        return v
    return [clean(x) for x in items]
def read_context(db,row):
    result=mcp_tools.invoke(db,mcp_tools.Context(row["actor_user_id"],row["workspace_id"],row["connection_id"],uuid4()),
        row["server"],row["tool"],row["arguments"])
    data=stable(result["data"]);return data,cards(data)

def claim(engine,settings):
    with Session(engine) as db:
        expire(db)
        lost=db.execute(text("""SELECT id FROM a5_turns WHERE status='submitted' AND lease_until<now() ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED""")).scalar_one_or_none()
        if lost:
            status(db,lost,"ambiguous","submission_lease_expired");db.commit();return None
        hint=db.execute(text("""SELECT id,workspace_id FROM a5_turns WHERE status IN ('pending','preparing') AND retention_until>now()
            AND (lease_until IS NULL OR lease_until<now()) ORDER BY created_at,id LIMIT 1""")).mappings().one_or_none()
        if not hint:db.commit();return None
        lock(db,hint["workspace_id"])
        row=db.execute(text("""SELECT * FROM a5_turns WHERE id=:id AND status IN ('pending','preparing') AND retention_until>now()
            AND (lease_until IS NULL OR lease_until<now()) FOR UPDATE"""),{"id":hint["id"]}).mappings().one_or_none()
        if not row:db.commit();return None
        if not scope(db,row):
            status(db,row["id"],"failed","scope_changed");db.commit();return None
        owner=uuid4().hex
        db.execute(text("""UPDATE a5_turns SET status='preparing',lease_owner=:o,lease_until=now()+interval '5 minutes',updated_at=now() WHERE id=:id"""),{"o":owner,"id":row["id"]})
        db.commit();return {**row,"lease_owner":owner}
def fail(engine,row,error):
    with Session(engine) as db:
        lock(db,row["workspace_id"])
        current=db.execute(text("SELECT status,lease_owner FROM a5_turns WHERE id=:id FOR UPDATE"),{"id":row["id"]}).mappings().one()
        if current["status"]=="preparing" and current["lease_owner"]==row["lease_owner"]:status(db,row["id"],"failed",error)
        db.commit()
def prepare(engine,settings,row):
    with Session(engine) as db:
        data,items=read_context(db,row)
        lock(db,row["workspace_id"])
        current=db.execute(text("SELECT * FROM a5_turns WHERE id=:id FOR UPDATE"),{"id":row["id"]}).mappings().one()
        if current["status"]!="preparing" or current["lease_owner"]!=row["lease_owner"] or current["retention_until"]<=now() or not scope(db,current):
            raise ValueError("Turn fence changed")
        h=digest(data)
        if row["mode"]=="local" or not items:
            selection={"indices":list(range(len(items))),"focus":["review_evidence"] if items else ["insufficient_context"]}
            db.execute(text("UPDATE a5_turns SET context_hash=:h,selection=CAST(:s AS jsonb) WHERE id=:id"),{"h":h,"s":dump(selection),"id":row["id"]})
            status(db,row["id"],"ready");db.commit();return None
        a=a5_provider.approval(db,row["workspace_id"],row["connection_id"],settings)
        if not a or any(a[k]!=row[k] for k in ("approval_id","transfer_id","price_id")):raise ValueError("Approval changed")
        body=a5_provider.body_for(row["question"],model_cards(items),a)
        _,_,reserve=calculate(a["rates"],{"input_tokens":a["max_input_tokens"],"cached_input_tokens":0,"output_tokens":a["max_output_tokens"]},a["markup_eligible"])
        budget=db.execute(text("SELECT * FROM ai_workspace_budgets WHERE workspace_id=:w FOR UPDATE"),{"w":row["workspace_id"]}).mappings().one_or_none()
        if not budget or reserve>row["cap_usd"] or _exceeds(budget,delta_reserved=reserve):raise ValueError("Budget blocked")
        db.execute(text("UPDATE ai_workspace_budgets SET reserved_usd=reserved_usd+:v WHERE workspace_id=:w"),{"v":reserve,"w":row["workspace_id"]})
        db.execute(text("""UPDATE a5_turns SET status='submitted',reserved_usd=:v,context_hash=:h,question=NULL,
            lease_until=now()+interval '10 minutes',updated_at=now() WHERE id=:id"""),{"v":reserve,"h":h,"id":row["id"]})
        db.commit();return a,body,len(items)
def settle(engine,row,a,n,raw):
    rid,units=a1_provider.decode_usage(raw,SimpleNamespace(model_id=a["model_id"]))
    direct,markup,total=calculate(a["rates"],units,a["markup_eligible"])
    try:selection=a5_provider.validate(a1_provider.structured_output(raw),n)
    except (ValueError,TypeError,KeyError):selection=None
    with Session(engine) as db:
        lock(db,row["workspace_id"])
        current=db.execute(text("SELECT * FROM a5_turns WHERE id=:id FOR UPDATE"),{"id":row["id"]}).mappings().one()
        if current["status"]!="submitted" or current["lease_owner"]!=row["lease_owner"]:raise ValueError("Receipt fence changed")
        if db.execute(text("""SELECT EXISTS(SELECT 1 FROM ai_cost_events WHERE provider='openai' AND provider_request_id=:r
            UNION ALL SELECT 1 FROM ai_report_cost_events WHERE provider_request_id=:r)"""),{"r":rid}).scalar_one():raise ValueError("Duplicate receipt")
        db.execute(text("""INSERT INTO ai_copilot_cost_events(turn_id,price_id,provider_request_id,units,direct_usd,markup_usd,total_usd)
            VALUES(:id,:p,:r,CAST(:u AS jsonb),:d,:m,:t)"""),{"id":row["id"],"p":current["price_id"],"r":rid,"u":dump(canonical(quantities(units))),"d":direct,"m":markup,"t":total})
        db.execute(text("UPDATE ai_workspace_budgets SET reserved_usd=reserved_usd-:v,spent_usd=spent_usd+:t WHERE workspace_id=:w"),
            {"v":current["reserved_usd"],"t":total,"w":row["workspace_id"]})
        db.execute(text("UPDATE a5_turns SET reserved_usd=0 WHERE id=:id"),{"id":row["id"]})
        if selection is None or total>current["reserved_usd"] or total>current["cap_usd"] or not scope(db,current) or current["retention_until"]<=now():
            status(db,row["id"],"failed","invalid_result_or_scope")
        else:
            db.execute(text("UPDATE a5_turns SET selection=CAST(:s AS jsonb) WHERE id=:id"),{"s":dump(selection),"id":row["id"]})
            status(db,row["id"],"ready")
        db.commit()
def process_one(engine,settings,*,client_factory=None):
    if not settings.ai_copilot_enabled or not settings.ai_mcp_enabled:return "disabled"
    row=claim(engine,settings)
    if not row:return "idle"
    try:prepared=prepare(engine,settings,row)
    except (ValueError,HTTPException,TypeError,KeyError):fail(engine,row,"context_approval_or_budget_unavailable");return "failed"
    if prepared is None:return "ready"
    a,body,n=prepared
    try:
        raw=a1_provider.send_request(settings,body,row["id"],client_factory=client_factory)
        settle(engine,row,a,n,raw);return "settled"
    except Exception:
        with Session(engine) as db:
            lock(db,row["workspace_id"])
            current=db.execute(text("SELECT status,lease_owner FROM a5_turns WHERE id=:id FOR UPDATE"),{"id":row["id"]}).mappings().one()
            if current["status"]=="submitted" and current["lease_owner"]==row["lease_owner"]:status(db,row["id"],"ambiguous","unconfirmed_provider_usage")
            db.commit()
        return "ambiguous"
def result(db,row):
    if row["retention_until"]<=now():raise HTTPException(410,"Turn expired")
    if not scope(db,row):raise HTTPException(404,"Turn unavailable")
    response={"id":row["id"],"status":row["status"],"mode":row["mode"],"error_code":row["error_code"],"server":row["server"],"tool":row["tool"]}
    if row["status"]!="ready":return response
    data,items=read_context(db,row)
    if digest(data)!=row["context_hash"]:raise HTTPException(409,"Context changed; ask again using current data")
    selection=a5_provider.validate(row["selection"],len(items))
    selected=[items[i] for i in selection["indices"]]
    return {**response,"focus":selection["focus"],"references":selected,"answer":a5_routing.summary(row["tool"],selected),
        "context_hash":row["context_hash"],"limitation":"Bounded stored references only; no inferred identity, legal conclusion, approval or delivery."}
def main():
    import argparse,time
    from .config import get_settings
    from .db import get_engine
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--once",action="store_true");args=p.parse_args()
    s=get_settings()
    if not s.ai_copilot_enabled or not s.ai_mcp_enabled:raise SystemExit("A5 disabled")
    from .ops import heartbeat
    while True:
        outcome=process_one(get_engine(),s)
        heartbeat(get_engine(),s,'a5',error=outcome=='failed')
        if args.once:print(outcome);return
        if outcome=="idle":time.sleep(2)
if __name__=="__main__":main()
