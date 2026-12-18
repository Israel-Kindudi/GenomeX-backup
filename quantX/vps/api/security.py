# vps/api/security.py
from datetime import datetime, timedelta, timezone
from typing import Optional
import secrets
import hashlib
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials, APIKeyHeader
from jose import JWTError, jwt
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from .config import settings
from .db.session import get_db
from .db.models import APIKey, User


bearer_scheme = HTTPBearer(auto_error=False)
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def create_access_token(user_id: int, expires_minutes: Optional[int] = None) -> str:
    exp = datetime.now(timezone.utc) + timedelta(
        minutes=expires_minutes or settings.jwt_expiry_minutes
    )
    payload = {"sub": str(user_id), "exp": exp, "iat": datetime.now(timezone.utc)}
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode()).hexdigest()


def generate_api_key() -> tuple[str, str]:
    """Returns (raw_key, hashed_key). Store hash, return raw once."""
    raw = secrets.token_urlsafe(48)
    return raw, hash_api_key(raw)


async def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    if credentials is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing bearer token")
    try:
        payload = jwt.decode(
            credentials.credentials,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
        )
        user_id = int(payload["sub"])
    except (JWTError, KeyError, ValueError):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid token")
    
    result = await db.execute(select(User).where(User.id == user_id, User.active == True))
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "User not found")
    return user


async def get_api_key_owner(
    raw_key: Optional[str] = Depends(api_key_header),
    db: AsyncSession = Depends(get_db),
) -> APIKey:
    """For machine-to-machine auth (MT5 bridge → VPS)."""
    if not raw_key:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing X-API-Key")
    
    hashed = hash_api_key(raw_key)
    result = await db.execute(
        select(APIKey).where(APIKey.hashed_key == hashed, APIKey.active == True)
    )
    api_key = result.scalar_one_or_none()
    if api_key is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid API key")
    return api_key


async def get_current_actor(
    user: Optional[User] = Depends(get_current_user) if False else None,
    api_key: Optional[APIKey] = Depends(get_api_key_owner) if False else None,
) -> dict:
    """
    Accept EITHER JWT (users) OR API key (machines).
    Usage: actor: dict = Depends(auth_required)
    """
    # Manual dispatch — bearer and api_key are optional individually
    raise NotImplementedError


# Simpler: use two dependency functions
async def auth_required(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    raw_key: Optional[str] = Depends(api_key_header),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Accept JWT OR API key. Returns {'type': 'user'|'api_key', 'id': int}."""
    if credentials:
        try:
            payload = jwt.decode(
                credentials.credentials,
                settings.jwt_secret,
                algorithms=[settings.jwt_algorithm],
            )
            return {"type": "user", "id": int(payload["sub"])}
        except (JWTError, KeyError, ValueError):
            pass
    
    if raw_key:
        hashed = hash_api_key(raw_key)
        result = await db.execute(
            select(APIKey).where(APIKey.hashed_key == hashed, APIKey.active == True)
        )
        api_key = result.scalar_one_or_none()
        if api_key:
            return {"type": "api_key", "id": api_key.id}
    
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Authentication required")