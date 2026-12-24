"""Workspace financial review. Never turn estimated or ambiguous costs into actual charges."""
from decimal import Decimal,ROUND_HALF_UP
from sqlalchemy import text
from fastapi import HTTPException
from .ai_costs import amount
from .models import AuditLog
ZERO=Decimal(0)
AGENTS=("A1","A2","A3","A4","A5","unclassified")
def money(v):
    return format(v if v is not None else ZERO,"f")
def audit(db,w,a,kind,ident):
    db.add(AuditLog(workspace_id=w,actor_user_id=a,event_type="billing."+kind,object_type="workspace",object_id=w,metadata_json={"record_id":str(ident)}))
def lock_owner(db,w,a):
    db.execute(text("SELECT id FROM workspaces WHERE id=:w FOR UPDATE"),{"w":w})
    if not db.execute(text("""SELECT EXISTS(SELECT 1 FROM workspace_memberships m JOIN workspaces w ON w.id=m.workspace_id
        JOIN users u ON u.id=m.user_id WHERE m.workspace_id=:w AND m.user_id=:a AND m.role='owner'
        AND m.status='active' AND w.status='active' AND u.is_active)"""),{"w":w,"a":a}).scalar_one():
        raise HTTPException(403,"Active owner required")
def summary(db,w):
    # One SQL snapshot: financial counters and source events cannot be observed at different commits.
    rows=db.execute(text("""WITH actual AS (
       SELECT agent,sum(direct_usd) direct,sum(markup_usd) markup,sum(total_usd) total,count(*) events
       FROM billing_actual_events WHERE workspace_id=:w GROUP BY agent
      ), held AS (
       SELECT agent,sum(reserved_usd) held,count(*) FILTER(WHERE status='ambiguous') ambiguous
       FROM billing_held_reservations WHERE workspace_id=:w GROUP BY agent
      ), agents(agent) AS (VALUES('A1'),('A2'),('A3'),('A4'),('A5'),('unclassified'))
      SELECT agents.agent,coalesce(actual.direct,0) direct,coalesce(actual.markup,0) markup,coalesce(actual.total,0) total,
       coalesce(actual.events,0) events,coalesce(held.held,0) held,coalesce(held.ambiguous,0) ambiguous,
       b.cap_usd,b.reserved_usd,b.spent_usd
      FROM agents LEFT JOIN actual USING(agent) LEFT JOIN held USING(agent)
      LEFT JOIN ai_workspace_budgets b ON b.workspace_id=:w ORDER BY agents.agent"""),{"w":w}).mappings().all()
    budget=rows[0];total=sum((r["total"] for r in rows),ZERO);held=sum((r["held"] for r in rows),ZERO)
    adjustments=db.execute(text("SELECT coalesce(sum(amount_usd),0) FROM billing_adjustments WHERE workspace_id=:w"),{"w":w}).scalar_one()
    cap=budget["cap_usd"];spent=budget["spent_usd"];reserved=budget["reserved_usd"]
    return {"currency":"USD","scope":"workspace_lifetime","agents":[{"agent":r["agent"],"direct_usd":money(r["direct"]),
        "markup_usd":money(r["markup"]),"actual_usd":money(r["total"]),"held_usd":money(r["held"]),
        "metered_events":r["events"],"ambiguous":r["ambiguous"]} for r in rows],
        "actual_usd":money(total),"held_usd":money(held),"adjustments_usd":money(adjustments),
        "budget":None if cap is None else {"cap_usd":money(cap),"spent_usd":money(spent),"reserved_usd":money(reserved),"remaining_usd":money(max(ZERO,cap-spent-reserved))},
        "reconciled":(total==spent and held==reserved) if cap is not None else total==held==0,
        "provider_statement_verified":False,"payment_enabled":False,"tax_status":"not_reviewed",
        "coverage":"Metered AI calls only; A3/local work, storage, messaging and other infrastructure are not priced here."}
def cap(db,w,a,p):
    lock_owner(db,w,a);value=amount(p["cap_usd"])
    if value>=1000000000:raise ValueError("Cap exceeds supported range")
    old=db.execute(text("SELECT * FROM billing_cap_changes WHERE workspace_id=:w AND request_id=:r"),{"w":w,"r":p["request_id"]}).mappings().one_or_none()
    if old:
        if old["new_cap"]!=value or old["reason"]!=p["reason"]:raise ValueError("Request ID reused")
        return old["id"]
    budget=db.execute(text("SELECT * FROM ai_workspace_budgets WHERE workspace_id=:w FOR UPDATE"),{"w":w}).mappings().one_or_none()
    if budget and value<budget["spent_usd"]+budget["reserved_usd"]:raise ValueError("Cap cannot erase incurred or held usage")
    snap=summary(db,w)
    if not snap["reconciled"]:raise ValueError("Counter discrepancy requires operator review")
    db.execute(text("""INSERT INTO ai_workspace_budgets(workspace_id,cap_usd,approved_at) VALUES(:w,:v,now())
        ON CONFLICT(workspace_id) DO UPDATE SET cap_usd=excluded.cap_usd,approved_at=now()"""),{"w":w,"v":value})
    ident=db.execute(text("""INSERT INTO billing_cap_changes(workspace_id,actor_user_id,request_id,previous_cap,new_cap,reason)
        VALUES(:w,:a,:r,:old,:v,:reason) RETURNING id"""),{"w":w,"a":a,"r":p["request_id"],"old":budget["cap_usd"] if budget else None,"v":value,"reason":p["reason"]}).scalar_one()
    audit(db,w,a,"cap_changed",ident);db.commit();return ident
def period(p):
    if not 1<=(p["end"]-p["start"]).days<=366:raise ValueError("Choose a bounded UTC period")
def period_totals(db,w,p):
    period(p)
    return db.execute(text("""SELECT coalesce(sum(direct_usd),0) direct,coalesce(sum(markup_usd),0) markup,
        coalesce(sum(total_usd),0) total,count(*) events FROM billing_actual_events WHERE workspace_id=:w
        AND created_at>=CAST(:start AS timestamp) AT TIME ZONE 'UTC' AND created_at<CAST(:end AS timestamp) AT TIME ZONE 'UTC'
        AND (CAST(:provider AS text) IS NULL OR provider=:provider)"""),{"w":w,**p}).mappings().one()
def invoice(db,w,start,end):
    p={"start":start,"end":end,"provider":None};totals=period_totals(db,w,p)
    adjustments=db.execute(text("""SELECT coalesce(sum(amount_usd),0) FROM billing_adjustments WHERE workspace_id=:w
       AND created_at>=CAST(:start AS timestamp) AT TIME ZONE 'UTC' AND created_at<CAST(:end AS timestamp) AT TIME ZONE 'UTC'"""),{"w":w,**p}).scalar_one()
    subtotal=totals["total"]+adjustments
    return {"kind":"non_payable_review_statement","currency":"USD","period_start":start,"period_end_exclusive":end,
        "direct_usd":money(totals["direct"]),"markup_usd":money(totals["markup"]),"actual_usd":money(totals["total"]),
        "adjustments_usd":money(adjustments),"subtotal_usd":money(subtotal.quantize(Decimal("0.01"),rounding=ROUND_HALF_UP)),
        "tax_usd":None,"total_due_usd":None,"payment_status":"disabled","metered_events":totals["events"]}
def statement(db,w,a,p):
    lock_owner(db,w,a);period(p);v=amount(p["statement_direct_usd"])
    old=db.execute(text("SELECT * FROM billing_statement_reviews WHERE workspace_id=:w AND request_id=:r"),{"w":w,"r":p["request_id"]}).mappings().one_or_none()
    if old:
        if (old["period_start"],old["period_end"],old["provider"],old["statement_direct_usd"],old["statement_sha256"],old["note"])!=(p["start"],p["end"],p["provider"],v,p["statement_sha256"],p["note"]):raise ValueError("Request ID reused")
        return old["id"]
    recorded=period_totals(db,w,p)["direct"]
    ident=db.execute(text("""INSERT INTO billing_statement_reviews(workspace_id,actor_user_id,request_id,period_start,period_end,
      provider,statement_direct_usd,recorded_direct_usd,statement_sha256,note)
      VALUES(:w,:a,:request_id,:start,:end,:provider,:v,:recorded,:statement_sha256,:note) RETURNING id"""),{"w":w,"a":a,**p,"v":v,"recorded":recorded}).scalar_one()
    audit(db,w,a,"statement_reviewed",ident);db.commit();return ident
def adjust(db,w,a,p):
    lock_owner(db,w,a);v=amount(p["amount_usd"])
    if not v:raise ValueError("Nonzero adjustment required")
    if p["direction"]=="credit":v=-v
    old=db.execute(text("SELECT * FROM billing_adjustments WHERE workspace_id=:w AND request_id=:r"),{"w":w,"r":p["request_id"]}).mappings().one_or_none()
    if old:
        if (old["statement_review_id"],old["amount_usd"],old["reason"])!=(p["statement_review_id"],v,p["reason"]):raise ValueError("Request ID reused")
        return old["id"]
    if not db.execute(text("SELECT EXISTS(SELECT 1 FROM billing_statement_reviews WHERE id=:id AND workspace_id=:w)"),{"id":p["statement_review_id"],"w":w}).scalar_one():raise HTTPException(404,"Statement review unavailable")
    ident=db.execute(text("""INSERT INTO billing_adjustments(workspace_id,actor_user_id,request_id,statement_review_id,amount_usd,reason)
      VALUES(:w,:a,:request_id,:statement_review_id,:v,:reason) RETURNING id"""),{"w":w,"a":a,**p,"v":v}).scalar_one()
    # Commercial corrections never modify provider events or execution caps.
    audit(db,w,a,"adjustment",ident);db.commit();return ident
