"""Local-only personal Gmail trial transport. No official delivery or retry."""
import re
import ssl
import smtplib
from email.message import EmailMessage
from hashlib import sha256
from sqlalchemy import text

ADDRESS=re.compile(r"[A-Za-z0-9][A-Za-z0-9._+]{0,63}@gmail\.com",re.I)
PASSWORD=re.compile(r"[A-Za-z0-9]{16}")

def recipient(s):
    if s.safesphere_profile!="hackathon":
        return None
    target=s.cybercrime_email.strip()
    if not ADDRESS.fullmatch(target) or not ADDRESS.fullmatch(s.smtp_email.strip()) or not PASSWORD.fullmatch(s.smtp_app_password.replace(" ","")):
        return None
    return target

def recipient_hash(value):
    return sha256(value.lower().encode()).hexdigest()

def status(db,w,case,report,target):
    event=db.execute(text("""SELECT event_type FROM audit_logs WHERE workspace_id=:w AND object_id=:case
        AND event_type IN ('evidence.package_trial_email_claimed','evidence.package_trial_email_accepted','evidence.package_trial_email_ambiguous')
        AND metadata->>'report_id'=:report AND metadata->>'recipient_hash'=:recipient
        ORDER BY CASE event_type WHEN 'evidence.package_trial_email_accepted' THEN 2
            WHEN 'evidence.package_trial_email_ambiguous' THEN 1 ELSE 0 END DESC LIMIT 1"""),
        {"w":w,"case":case,"report":str(report),"recipient":recipient_hash(target)}).scalar_one_or_none()
    if event:
        return "accepted" if event.endswith("_accepted") else "ambiguous"
    return None

def message(s,raw,expected_hash):
    target=recipient(s)
    if not target or not isinstance(raw,bytes) or not 0<len(raw)<=8388608 or not raw.startswith(b"%PDF-") or sha256(raw).hexdigest()!=expected_hash:
        raise ValueError("Verified trial PDF and credentials required")
    msg=EmailMessage()
    msg["From"]=s.smtp_email.strip()
    msg["To"]=target
    msg["Subject"]="SafeSphere AI — private hackathon trial report (not an official submission)"
    msg.set_content("This is a private, human-approved hackathon trial. The attached draft is not a legal finding or official cybercrime submission.")
    msg.add_attachment(raw,maintype="application",subtype="pdf",filename="safesphere-trial-report.pdf")
    return msg

def send(s,msg,*,smtp_factory=None):
    target=recipient(s)
    if not target or msg["To"]!=target or msg["From"]!=s.smtp_email.strip() or msg["Bcc"] or msg["Cc"]:
        raise ValueError("Trial recipient changed")
    factory=smtp_factory or smtplib.SMTP_SSL
    with factory("smtp.gmail.com",465,timeout=20,context=ssl.create_default_context()) as smtp:
        smtp.login(s.smtp_email.strip(),s.smtp_app_password.replace(" ",""))
        if smtp.send_message(msg,from_addr=s.smtp_email.strip(),to_addrs=[target]):
            raise ValueError("Trial email refused")
