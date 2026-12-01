import logging
from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Any
import jwt
import bcrypt
from fastapi import Request, HTTPException, status
from fastapi.responses import RedirectResponse
from backend.app.config import settings

logger = logging.getLogger("honeybadger.auth")

COOKIE_NAME = "honeybadger_session"

def hash_password(password: str) -> str:
    """Hashes a password with bcrypt."""
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")

def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verifies a plain password against a bcrypt hash."""
    try:
        return bcrypt.checkpw(plain_password.encode("utf-8"), hashed_password.encode("utf-8"))
    except Exception:
        return False

def create_access_token(data: Dict[str, Any], expires_delta: Optional[timedelta] = None) -> str:
    """Generates a signed JWT session token."""
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.now(timezone.utc) + expires_delta
    else:
        expire = datetime.now(timezone.utc) + timedelta(hours=settings.jwt_expire_hours)
    
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, settings.secret_key, algorithm=settings.jwt_algorithm)
    return encoded_jwt

def decode_access_token(token: str) -> Optional[Dict[str, Any]]:
    """Decodes and validates a signed JWT token."""
    try:
        payload = jwt.decode(token, settings.secret_key, algorithms=[settings.jwt_algorithm])
        return payload
    except jwt.PyJWTError:
        return None

def get_current_user_from_request(request: Request) -> Optional[Dict[str, Any]]:
    """
    Extracts current user session from HTTP-only cookie or Authorization header.
    """
    # 1. Check HTTP-only cookie
    token = request.cookies.get(COOKIE_NAME)
    
    # 2. Check Authorization header
    if not token:
        auth_header = request.headers.get("Authorization")
        if auth_header and auth_header.startswith("Bearer "):
            token = auth_header[7:].strip()
            
    # 3. Check query param (e.g. for WebSockets)
    if not token:
        token = request.query_params.get("token")

    if not token:
        return None

    return decode_access_token(token)

async def require_auth(request: Request):
    """
    Dependency for protecting routes.
    Redirects HTML browser requests to /login, raises 401 for API requests.
    """
    user = get_current_user_from_request(request)
    if not user:
        accept_header = request.headers.get("Accept", "")
        if "text/html" in accept_header:
            raise HTTPException(
                status_code=status.HTTP_307_TEMPORARY_REDIRECT,
                headers={"Location": "/login"}
            )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Nicht authentifiziert. Bitte einloggen."
        )
    return user
