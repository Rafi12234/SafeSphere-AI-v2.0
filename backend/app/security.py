from datetime import datetime, timedelta, timezone
from uuid import UUID

import jwt
from fastapi import HTTPException, Request, status
from pwdlib import PasswordHash

from .config import get_settings

password_hash = PasswordHash.recommended()
ALGORITHM = "HS256"


def hash_password(password: str) -> str:
    return password_hash.hash(password)


def verify_password(password: str, hashed: str) -> bool:
    return password_hash.verify(password, hashed)


def create_session_token(user_id: UUID, session_id: UUID) -> str:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "jti": str(session_id),
        "iat": now,
        "exp": now + timedelta(hours=settings.session_hours),
        "iss": "safesphere-ai",
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=ALGORITHM)


def session_identity(request: Request) -> tuple[UUID, UUID]:
    token = request.cookies.get(get_settings().cookie_name)
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    try:
        payload = jwt.decode(token, get_settings().jwt_secret, algorithms=[ALGORITHM], issuer="safesphere-ai")
        return UUID(payload["sub"]), UUID(payload["jti"])
    except (jwt.InvalidTokenError, ValueError, KeyError):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session expired or invalid") from None


def user_id_from_request(request: Request) -> UUID:
    return session_identity(request)[0]
