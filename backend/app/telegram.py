"""Telegram private account binding, verified inbox and minimal notification transport."""
from datetime import datetime,timezone,timedelta
from hashlib import sha256
from hmac import compare_digest,new as hmac_new
import http.client,json,re,secrets
from urllib.parse import urlsplit
from uuid import uuid4
from sqlalchemy import text
from sqlalchemy.orm import Session
from .models import AuditLog
from .posts import _selected_connection
from .processing_queue import _authorized

TOKEN=re.compile(r"^([1-9][0-9]{0,15}):[A-Za-z0-9_-]{20,100}$")
SECRET=re.compile(r"^[A-Za-z0-9_-]{32,256}$")
USERNAME=re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")
START=re.compile(r"^/start ([A-Za-z0-9_-]{43})$")
def now():return datetime.now(timezone.utc)
def bot_id(s):
    m=TOKEN.fullmatch(s.telegram_bot_token)
    return int(m.group(1)) if m else None
def configured(s):
    if not(s.telegram_enabled and bot_id(s) and SECRET.fullmatch(s.telegram_webhook_secret) and USERNAME.fullmatch(s.telegram_bot_username)):return False
    try:
        p=urlsplit(s.app_origin)
        return bool(p.hostname and not p.username and not p.password and not p.query and not p.fragment and p.path in ("","/") and
            (p.scheme=="https" or (p.scheme=="http" and p.hostname in ("localhost","127.0.0.1"))))
    except ValueError:return False
def verified_secret(s,value):
    return configured(s) and isinstance(value,str) and compare_digest(value,s.telegram_webhook_secret)
def token_hash(v):return sha256(v.encode()).hexdigest()
def code(s,pair,chat):
    value=hmac_new(s.telegram_webhook_secret.encode(),f"pair:{pair}:{chat}".encode(),"sha256").digest()
    return f"{int.from_bytes(value[:8],'big')%100000000:08d}"
def active_member(db,w,a):
    return db.execute(text("""SELECT EXISTS(SELECT 1 FROM workspace_memberships m JOIN workspaces w ON w.id=m.workspace_id
        WHERE m.workspace_id=:w AND m.user_id=:a AND m.status='active' AND w.status='active' AND EXISTS(SELECT 1 FROM users u WHERE u.id=m.user_id AND u.is_active))"""),{"w":w,"a":a}).scalar_one()
def lock_workspace(db,w):
    db.execute(text("SELECT id FROM workspaces WHERE id=:w FOR UPDATE"),{"w":w})
def audit(db,w,a,kind,ident):
    db.add(AuditLog(workspace_id=w,actor_user_id=a,event_type="telegram."+kind,object_type="telegram_link",
        object_id=ident,metadata_json={}))
def link_for(db,s,w,a):
    return db.execute(text("""SELECT * FROM telegram_links WHERE bot_id=:b AND workspace_id=:w AND actor_user_id=:a AND revoked_at IS NULL"""),
        {"b":bot_id(s),"w":w,"a":a}).mappings().one_or_none()
def create_pair(db,s,w,a):
    lock_workspace(db,w)
    if not active_member(db,w,a) or link_for(db,s,w,a):raise ValueError("Unlink existing account first")
    n=db.execute(text("""SELECT count(*) FROM (SELECT 1 FROM telegram_pairings WHERE workspace_id=:w AND actor_user_id=:a
        AND created_at>now()-interval '1 hour' LIMIT 5) q"""),{"w":w,"a":a}).scalar_one()
    if n>=5:raise ValueError("Pairing rate exceeded")
    db.execute(text("""UPDATE telegram_pairings SET state='cancelled',token_hash=NULL WHERE workspace_id=:w AND actor_user_id=:a AND state IN ('pending','claimed')"""),{"w":w,"a":a})
    token=secrets.token_urlsafe(32)
    ident=db.execute(text("""INSERT INTO telegram_pairings(bot_id,workspace_id,actor_user_id,token_hash,expires_at)
        VALUES(:b,:w,:a,:h,now()+interval '5 minutes') RETURNING id"""),{"b":bot_id(s),"w":w,"a":a,"h":token_hash(token)}).scalar_one()
    db.commit()
    return {"pairing_id":ident,"url":"https://t.me/"+s.telegram_bot_username+"?start="+token,"expires_in_seconds":300}
def confirm_pair(db,s,w,a,ident,entered,notifications):
    lock_workspace(db,w)
    row=db.execute(text("""SELECT * FROM telegram_pairings WHERE id=:id AND workspace_id=:w AND actor_user_id=:a AND bot_id=:b
        AND state='claimed' AND expires_at>now() AND attempts<5 FOR UPDATE"""),{"id":ident,"w":w,"a":a,"b":bot_id(s)}).mappings().one_or_none()
    if not row or not active_member(db,w,a) or link_for(db,s,w,a):raise ValueError("Pairing unavailable")
    if not compare_digest(code(s,ident,row["candidate_chat_id"]),entered):
        db.execute(text("""UPDATE telegram_pairings SET attempts=attempts+1,state=CASE WHEN attempts=4 THEN 'cancelled' ELSE state END WHERE id=:id"""),{"id":ident})
        db.commit();raise ValueError("Invalid pairing code")
    link=db.execute(text("""INSERT INTO telegram_links(bot_id,chat_id,workspace_id,actor_user_id,notifications)
        VALUES(:b,:chat,:w,:a,:n) ON CONFLICT DO NOTHING RETURNING id"""),{"b":bot_id(s),"chat":row["candidate_chat_id"],"w":w,"a":a,"n":notifications}).scalar_one_or_none()
    if not link:raise ValueError("Pairing unavailable; unlink any existing binding")
    db.execute(text("UPDATE telegram_pairings SET state='confirmed',token_hash=NULL WHERE id=:id"),{"id":ident})
    audit(db,w,a,"linked",link);db.commit();return link
def revoke(db,link):
    db.execute(text("UPDATE telegram_links SET revoked_at=now(),notifications=false WHERE id=:id AND revoked_at IS NULL"),{"id":link["id"]})
    db.execute(text("UPDATE telegram_outbox SET status='cancelled' WHERE link_id=:id AND status='pending'"),{"id":link["id"]})
    db.execute(text("DELETE FROM telegram_feedback WHERE link_id=:id"),{"id":link["id"]})
    audit(db,link["workspace_id"],link["actor_user_id"],"unlinked",link["id"])
def parse_update(raw):
    if not isinstance(raw,dict) or type(raw.get("update_id")) is not int or not 0<=raw["update_id"]<2**63:return None
    m=raw.get("message")
    if not isinstance(m,dict) or any(k in m for k in ("forward_origin","forward_from","forward_from_chat","sender_chat","via_bot","is_automatic_forward")):return None
    chat=m.get("chat");user=m.get("from");stamp=m.get("date");body=m.get("text")
    if not isinstance(chat,dict) or not isinstance(user,dict) or chat.get("type")!="private" or user.get("is_bot") is not False:return None
    ident=chat.get("id")
    if type(ident) is not int or type(user.get("id")) is not int or ident!=user["id"] or not 0<ident<2**63:return None
    if type(stamp) is not int or not now().timestamp()-86400<=stamp<=now().timestamp()+300:return None
    if not isinstance(body,str) or len(body)>1300:return None
    body=body.strip();match=START.fullmatch(body)
    if match:return raw["update_id"],ident,"pair",token_hash(match.group(1))
    if body.startswith("/revise ") and 1<=len(body[8:].strip())<=1200:return raw["update_id"],ident,"revise",body[8:].strip()
    commands={"/start":"help","/help":"help","help":"help","/status":"status","status":"status","/cases":"cases","cases":"cases",
        "/report":"report","report":"report","/unlink":"unlink","/optout":"optout","/stop":"optout"}
    # Unknown content, including approval requests, never triggers an action.
    if body.lower() in commands:return raw["update_id"],ident,commands[body.lower()],None
    return None
def ingest(db,s,raw):
    item=parse_update(raw)
    if not item:return False
    update,chat,kind,content=item;b=bot_id(s)
    link=None
    if kind!="pair":
        link=db.execute(text("SELECT id FROM telegram_links WHERE bot_id=:b AND chat_id=:c AND revoked_at IS NULL"),{"b":b,"c":chat}).scalar_one_or_none()
        if not link:return False
    n=db.execute(text("""SELECT count(*) FROM (SELECT 1 FROM telegram_inbox WHERE bot_id=:b AND chat_id=:c AND created_at>now()-interval '1 minute' LIMIT 30) q"""),{"b":b,"c":chat}).scalar_one()
    if n>=30:return False
    inserted=db.execute(text("""INSERT INTO telegram_inbox(bot_id,update_id,chat_id,kind,content,link_id)
        VALUES(:b,:u,:c,:k,:v,:l) ON CONFLICT DO NOTHING RETURNING update_id"""),{"b":b,"u":update,"c":chat,"k":kind,"v":content,"l":link}).scalar_one_or_none()
    db.commit();return inserted is not None
def enqueue(db,b,chat,kind,key,*,link=None,pair=None):
    db.execute(text("""INSERT INTO telegram_outbox(bot_id,chat_id,kind,event_key,link_id,pairing_id)
        VALUES(:b,:c,:k,:key,:l,:p) ON CONFLICT(event_key) DO NOTHING"""),{"b":b,"c":chat,"k":kind,"key":key,"l":link,"p":pair})
def inbox_one(engine,s):
    with Session(engine) as db:
        row=db.execute(text("""SELECT * FROM telegram_inbox WHERE bot_id=:b AND status='pending'
            ORDER BY created_at,update_id LIMIT 1 FOR UPDATE SKIP LOCKED"""),{"b":bot_id(s)}).mappings().one_or_none()
        if not row:return False
        b=row["bot_id"];chat=row["chat_id"];kind=row["kind"];key=f"reply:{b}:{row['update_id']}";handled=False
        if kind=="pair":
            p=db.execute(text("""SELECT * FROM telegram_pairings WHERE bot_id=:b AND token_hash=:h AND state='pending'
                AND expires_at>now() FOR UPDATE SKIP LOCKED"""),{"b":b,"h":row["content"]}).mappings().one_or_none()
            if p and active_member(db,p["workspace_id"],p["actor_user_id"]) and not db.execute(text("""SELECT EXISTS(SELECT 1 FROM telegram_links WHERE bot_id=:b AND chat_id=:c AND revoked_at IS NULL)"""),{"b":b,"c":chat}).scalar_one():
                db.execute(text("""UPDATE telegram_pairings SET state='claimed',token_hash=NULL,candidate_chat_id=:c WHERE id=:id"""),{"c":chat,"id":p["id"]})
                enqueue(db,b,chat,"pair",key,pair=p["id"]);handled=True
        else:
            link=db.execute(text("""SELECT * FROM telegram_links WHERE id=:id AND bot_id=:b AND chat_id=:c AND revoked_at IS NULL"""),{"id":row["link_id"],"b":b,"c":chat}).mappings().one_or_none()
            if link:
                lock_workspace(db,link["workspace_id"])
                link=db.execute(text("SELECT * FROM telegram_links WHERE id=:id AND revoked_at IS NULL FOR UPDATE"),{"id":link["id"]}).mappings().one_or_none()
            if link and active_member(db,link["workspace_id"],link["actor_user_id"]):
                if kind=="unlink":revoke(db,link);handled=True
                elif kind=="revise":
                    conn=_selected_connection(db,link["workspace_id"])
                    if _authorized(conn,link["workspace_id"]) and conn.retention_days and row["content"]:
                        db.execute(text("""INSERT INTO telegram_feedback(link_id,workspace_id,actor_user_id,connection_id,bot_id,update_id,body,retention_until)
                            VALUES(:l,:w,:a,:c,:b,:u,:v,now()+least(interval '24 hours',make_interval(days=>:days))) ON CONFLICT DO NOTHING"""),
                            {"l":link["id"],"w":link["workspace_id"],"a":link["actor_user_id"],"c":conn.id,"b":b,"u":row["update_id"],"v":row["content"],"days":conn.retention_days})
                        enqueue(db,b,chat,kind,key,link=link["id"]);handled=True
                else:
                    if kind=="optout":db.execute(text("UPDATE telegram_links SET notifications=false WHERE id=:id"),{"id":link["id"]})
                    enqueue(db,b,chat,kind,key,link=link["id"]);handled=True
        db.execute(text("UPDATE telegram_inbox SET status=:s,content=NULL WHERE bot_id=:b AND update_id=:u"),
            {"s":"done" if handled else "ignored","b":b,"u":row["update_id"]})
        db.commit();return True
def notice_one(engine,s):
    with Session(engine) as db:
        hint=db.execute(text("""SELECT id,workspace_id FROM telegram_links WHERE bot_id=:b AND revoked_at IS NULL AND notifications
            AND next_notice_at<=now() ORDER BY next_notice_at,id LIMIT 1"""),{"b":bot_id(s)}).mappings().one_or_none()
        if not hint:return False
        lock_workspace(db,hint["workspace_id"])
        link=db.execute(text("""SELECT * FROM telegram_links WHERE id=:id AND revoked_at IS NULL AND notifications AND next_notice_at<=now() FOR UPDATE"""),{"id":hint["id"]}).mappings().one_or_none()
        if not link:return False
        w=link["workspace_id"];c=_selected_connection(db,w)
        if active_member(db,w,link["actor_user_id"]) and _authorized(c,w):
            found=db.execute(text("""SELECT EXISTS(SELECT 1 FROM report_versions WHERE workspace_id=:w AND connection_id=:c
                AND created_at>:after AND retention_until>now() UNION ALL SELECT 1 FROM ai_incident_groups
                WHERE workspace_id=:w AND connection_id=:c AND updated_at>:after AND current_count>0)"""),{"w":w,"c":c.id,"after":link["notice_cursor"]}).scalar_one()
            if found:enqueue(db,link["bot_id"],link["chat_id"],"notice",f"notice:{link['id']}:{link['notice_cursor'].isoformat()}",link=link["id"])
        db.execute(text("UPDATE telegram_links SET notice_cursor=now(),next_notice_at=now()+interval '1 minute' WHERE id=:id"),{"id":link["id"]})
        db.commit();return True
def message(s,row):
    root=s.app_origin.rstrip("/")
    if row["kind"]=="pair":return "SafeSphere linking code: "+code(s,row["pairing_id"],row["chat_id"])+". Enter it in your signed-in Settings within five minutes. Never share this code."
    return {
        "help":"SafeSphere: /status /cases /report /revise <feedback> /optout /unlink. Final approval is in the app: "+root+"/cases",
        "status":"Open your authenticated SafeSphere dashboard for current progress: "+root+"/dashboard",
        "cases":"Open your authorized cases: "+root+"/cases",
        "report":"Review report versions in SafeSphere: "+root+"/cases",
        "revise":"Feedback saved for your review in SafeSphere. Open Settings to see it: "+root+"/settings",
        "optout":"Automatic notifications are off. You can re-enable them in SafeSphere Settings.",
        "notice":"SafeSphere has new case or report activity. Sign in to review: "+root+"/cases"
    }[row["kind"]]
def transport(s,chat,body):
    # Fixed HTTPS destination, no redirects, no URL/token in exceptions or logs.
    connection=http.client.HTTPSConnection("api.telegram.org",timeout=15)
    try:
        data=json.dumps({"chat_id":chat,"text":body,"link_preview_options":{"is_disabled":True},"allow_paid_broadcast":False}).encode()
        connection.request("POST","/bot"+s.telegram_bot_token+"/sendMessage",body=data,headers={"Content-Type":"application/json"})
        response=connection.getresponse();raw=response.read(65537)
        if len(raw)>65536:raise ValueError("Response bound")
        result=json.loads(raw)
        if response.status==429 and result.get("ok") is False and result.get("error_code")==429:return "retry",None
        if response.status in (400,403) and result.get("ok") is False:return "failed",None
        if response.status!=200 or result.get("ok") is not True:raise ValueError("Unconfirmed transport")
        value=result.get("result")
        if not isinstance(value,dict) or type(value.get("message_id")) is not int or value.get("chat",{}).get("id")!=chat:raise ValueError("Unconfirmed receipt")
        return "sent",value["message_id"]
    finally:connection.close()
def outbox_one(engine,s,*,sender=transport):
    with Session(engine) as db:
        lost=db.execute(text("""SELECT id FROM telegram_outbox WHERE bot_id=:b AND status='submitted' AND lease_until<now()
            ORDER BY available_at LIMIT 1 FOR UPDATE SKIP LOCKED"""),{"b":bot_id(s)}).scalar_one_or_none()
        if lost:
            db.execute(text("UPDATE telegram_outbox SET status='ambiguous',lease_owner=NULL,lease_until=NULL,error_code='unconfirmed_delivery' WHERE id=:id"),{"id":lost});db.commit();return True
        row=db.execute(text("""SELECT * FROM telegram_outbox WHERE bot_id=:b AND status='pending' AND available_at<=now()
            ORDER BY available_at,id LIMIT 1 FOR UPDATE SKIP LOCKED"""),{"b":bot_id(s)}).mappings().one_or_none()
        if not row:return False
        if row["kind"]=="pair":
            subject=db.execute(text("""SELECT workspace_id,actor_user_id FROM telegram_pairings WHERE id=:id AND bot_id=:b
                AND state='claimed' AND expires_at>now() AND candidate_chat_id=:c"""),{"id":row["pairing_id"],"b":row["bot_id"],"c":row["chat_id"]}).mappings().one_or_none()
        else:
            subject=db.execute(text("""SELECT workspace_id,actor_user_id,notifications FROM telegram_links WHERE id=:id AND bot_id=:b
                AND chat_id=:c AND revoked_at IS NULL"""),{"id":row["link_id"],"b":row["bot_id"],"c":row["chat_id"]}).mappings().one_or_none()
        if not subject or not active_member(db,subject["workspace_id"],subject["actor_user_id"]) or (row["kind"]=="notice" and not subject["notifications"]):
            db.execute(text("UPDATE telegram_outbox SET status='cancelled' WHERE id=:id"),{"id":row["id"]});db.commit();return True
        owner=uuid4().hex
        db.execute(text("""UPDATE telegram_outbox SET status='submitted',attempts=attempts+1,lease_owner=:o,
            lease_until=now()+interval '2 minutes' WHERE id=:id"""),{"id":row["id"],"o":owner})
        db.commit()
    try:state,receipt=sender(s,row["chat_id"],message(s,row))
    except Exception:state,receipt="ambiguous",None
    if state=="retry":state="pending" if row["attempts"]+1<3 else "failed"
    if state not in ("pending","sent","failed","ambiguous"):state="ambiguous"
    if state=="sent" and (type(receipt) is not int or receipt<=0):state,receipt="ambiguous",None
    with Session(engine) as db:
        db.execute(text("""UPDATE telegram_outbox SET status=:s,message_id=:m,error_code=:e,lease_owner=NULL,lease_until=NULL,
            available_at=now()+interval '1 minute' WHERE id=:id AND status='submitted' AND lease_owner=:o"""),
            {"s":state,"m":receipt if state=="sent" else None,"e":None if state=="sent" else "unconfirmed_or_rejected","id":row["id"],"o":owner})
        db.commit();return True
def cleanup(engine):
    with Session(engine) as db:
        db.execute(text("""UPDATE telegram_pairings SET state='cancelled',token_hash=NULL WHERE expires_at<=now() AND state IN ('pending','claimed')"""))
        db.execute(text("DELETE FROM telegram_feedback WHERE retention_until<=now()"))
        db.execute(text("DELETE FROM telegram_inbox WHERE created_at<now()-interval '7 days'"))
        db.commit()
def main():
    import argparse,time
    from .config import get_settings
    from .db import get_engine
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--once",action="store_true");args=p.parse_args()
    s=get_settings()
    if not configured(s):raise SystemExit("Telegram not configured")
    from .ops import heartbeat
    engine=get_engine()
    while True:
        cleanup(engine)
        a=inbox_one(engine,s);b=notice_one(engine,s);c=outbox_one(engine,s)
        heartbeat(engine,s,'telegram')
        if args.once:return
        if not(a or b or c):time.sleep(2)
if __name__=="__main__":main()
