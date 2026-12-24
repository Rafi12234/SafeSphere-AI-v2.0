from hashlib import sha256
from types import SimpleNamespace
import pytest
from app import trial_mail
from app.config import Settings,apply_profile
from app.delivery_api import TrialSend
from pydantic import ValidationError
from uuid import uuid4

def settings(**kw):
    value=dict(safesphere_profile="hackathon",smtp_email="sender@gmail.com",smtp_app_password="abcd efgh ijkl mnop",cybercrime_email="trial@gmail.com")
    return SimpleNamespace(**(value|kw))

def test_local_fixed_recipient_and_verified_bytes():
    s=settings()
    raw=b"%PDF-1.4\nfixture"
    h=sha256(raw).hexdigest()
    assert trial_mail.recipient(s)=="trial@gmail.com"
    for wrong in (settings(safesphere_profile="advanced"),settings(cybercrime_email="agency@example.com"),settings(smtp_app_password="")):
        assert not trial_mail.recipient(wrong)
        with pytest.raises(ValueError):trial_mail.message(wrong,raw,h)
    with pytest.raises(ValueError):trial_mail.message(s,raw,"0"*64)
    msg=trial_mail.message(s,raw,h)
    assert next(msg.iter_attachments()).get_payload(decode=True)==raw
    calls=[]
    class SMTP:
        def __init__(self,host,port,**kw):
            assert host=="smtp.gmail.com" and port==465 and kw["context"]
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def login(self,user,password):
            assert user=="sender@gmail.com" and password=="abcdefghijklmnop"
        def send_message(self,message,*,from_addr,to_addrs):
            calls.append(to_addrs)
            return {}
    trial_mail.send(s,msg,smtp_factory=SMTP)
    assert calls==[["trial@gmail.com"]]
    msg.replace_header("To","other@gmail.com")
    with pytest.raises(ValueError):trial_mail.send(s,msg,smtp_factory=SMTP)
    assert len(calls)==1

def test_send_requires_explicit_consent():
    args=dict(expected_package_hash="0"*64,approval_id=uuid4(),expected_recipient="trial@gmail.com")
    with pytest.raises(ValidationError):TrialSend(**args)
    with pytest.raises(ValidationError):TrialSend(**args,consent=False)
    assert TrialSend(**args,consent=True).consent is True

def test_profile_preserves_local_smtp_without_exposing_secrets():
    s=apply_profile(Settings(_env_file=None,database_url="postgresql://fixture",jwt_secret="x"*32,
        safesphere_profile="hackathon",smtp_email="sender@gmail.com",smtp_app_password="abcdefghijklmnop",cybercrime_email="trial@gmail.com"))
    assert trial_mail.recipient(s)=="trial@gmail.com"
    assert "abcdefghijklmnop" not in repr(s) and "smtp_app_password" not in s.model_dump()
