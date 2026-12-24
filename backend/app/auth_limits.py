"""Shared PostgreSQL rate limits before expensive password operations."""
from hashlib import sha256
from hmac import new
from fastapi import HTTPException
from sqlalchemy import text
from functools import lru_cache
from .security import hash_password,verify_password

@lru_cache(maxsize=1)
def dummy_hash():
    return hash_password("synthetic-non-account-password")
def check_password(password,stored):
    # Unknown accounts still perform the password verification work.
    try:valid=verify_password(password,stored or dummy_hash())
    except Exception:valid=False
    return bool(stored and valid)
def _key(settings,action,email):
    return new(settings.jwt_secret.encode(),("auth-rate-v1:"+action+":"+email).encode(),sha256).hexdigest()
def reserve(db,settings,action,email):
    if not settings.security_hardening_enabled:return
    if action not in ("login","register"):raise ValueError("Invalid auth action")
    cap=settings.auth_login_global_limit if action=="login" else settings.auth_register_global_limit
    per=settings.auth_account_limit
    bucket=db.execute(text("SELECT date_bin(interval '15 minutes',now(),timestamptz '2000-01-01')")).scalar_one()
    def increment(key,limit):
        return db.execute(text("""INSERT INTO auth_attempt_buckets(bucket_start,action,key_hash,attempts)
          VALUES(:b,:a,:k,1) ON CONFLICT(bucket_start,action,key_hash)
          DO UPDATE SET attempts=auth_attempt_buckets.attempts+1 WHERE auth_attempt_buckets.attempts<:cap
          RETURNING attempts"""),{"b":bucket,"a":action,"k":key,"cap":limit}).scalar_one_or_none()
    # Same lock order; cap global work before allocating account keys.
    global_ok=increment(_key(settings,action,""),cap)
    account_ok=increment(_key(settings,action,email.casefold().strip()),per) if global_ok else None
    db.commit()
    if not global_ok or not account_ok:raise HTTPException(429,"Too many authentication attempts",headers={"Retry-After":"900"})
