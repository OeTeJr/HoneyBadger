import uuid
import logging
from typing import Optional
import requests
from fastapi import APIRouter, Request, Response, Form, HTTPException, Depends
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from pathlib import Path

from backend.app.config import settings
from backend.app.database import AsyncSessionLocal
from backend.app.models import UserModel, AuditLogModel, utcnow
from backend.app.auth import (
    hash_password, verify_password, create_access_token,
    get_current_user_from_request, COOKIE_NAME
)

logger = logging.getLogger("honeybadger.routes.auth")
router = APIRouter(tags=["authentication"])

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, error: Optional[str] = None):
    # If already logged in, redirect to dashboard
    current_user = get_current_user_from_request(request)
    if current_user:
        return RedirectResponse(url="/", status_code=302)

    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={
            "authentik_enabled": settings.authentik_enabled,
            "error": error
        }
    )

@router.post("/auth/login")
async def local_login(
    request: Request,
    response: Response,
    username: str = Form(...),
    password: str = Form(...)
):
    async with AsyncSessionLocal() as session:
        stmt = select(UserModel).where(UserModel.username == username.strip())
        res = await session.execute(stmt)
        user = res.scalar_one_or_none()

        if not user or not user.hashed_password or not verify_password(password, user.hashed_password):
            return templates.TemplateResponse(
                request=request,
                name="login.html",
                context={
                    "authentik_enabled": settings.authentik_enabled,
                    "error": "Ungültiger Benutzername oder Passwort."
                },
                status_code=401
            )

        if not user.is_active:
            return templates.TemplateResponse(
                request=request,
                name="login.html",
                context={
                    "authentik_enabled": settings.authentik_enabled,
                    "error": "Dieses Benutzerkonto ist deaktiviert."
                },
                status_code=403
            )

        token = create_access_token({
            "sub": user.username,
            "user_id": user.id,
            "is_admin": user.is_admin,
            "auth_provider": user.auth_provider or "local"
        })

        session.add(AuditLogModel(
            host_id="system",
            level="INFO",
            message=f"Benutzer '{user.username}' hat sich lokal angemeldet."
        ))
        await session.commit()

    resp = RedirectResponse(url="/", status_code=302)
    resp.set_cookie(
        key=COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        max_age=settings.jwt_expire_hours * 3600
    )
    return resp

@router.get("/auth/sso/login")
async def sso_login(request: Request):
    """Initiates Authentik OIDC OAuth2 authorization flow."""
    if not settings.authentik_base_url or not settings.authentik_client_id:
        raise HTTPException(
            status_code=400,
            detail="Authentik ist nicht konfiguriert (AUTHENTIK_BASE_URL oder AUTHENTIK_CLIENT_ID fehlt)."
        )

    redirect_uri = settings.authentik_redirect_uri or f"{str(request.base_url).rstrip('/')}/auth/sso/callback"
    state = str(uuid.uuid4())

    auth_endpoint = f"{settings.authentik_base_url}/application/o/authorize/"
    url = (
        f"{auth_endpoint}?"
        f"client_id={settings.authentik_client_id}&"
        f"response_type=code&"
        f"scope=openid+profile+email&"
        f"redirect_uri={redirect_uri}&"
        f"state={state}"
    )
    return RedirectResponse(url=url, status_code=302)

@router.get("/auth/sso/callback")
async def sso_callback(request: Request, code: Optional[str] = None, error: Optional[str] = None):
    """Handles Authentik authorization callback."""
    if error or not code:
        return RedirectResponse(url=f"/login?error={error or 'SSO abgebrochen'}", status_code=302)

    redirect_uri = settings.authentik_redirect_uri or f"{str(request.base_url).rstrip('/')}/auth/sso/callback"
    token_endpoint = f"{settings.authentik_base_url}/application/o/token/"
    userinfo_endpoint = f"{settings.authentik_base_url}/application/o/userinfo/"

    try:
        # 1. Exchange code for token
        token_resp = requests.post(
            token_endpoint,
            data={
                "grant_type": "authorization_code",
                "client_id": settings.authentik_client_id,
                "client_secret": settings.authentik_client_secret,
                "code": code,
                "redirect_uri": redirect_uri
            },
            timeout=10
        )
        token_resp.raise_for_status()
        tokens = token_resp.json()
        access_token = tokens.get("access_token")

        # 2. Fetch UserInfo
        userinfo_resp = requests.get(
            userinfo_endpoint,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=10
        )
        userinfo_resp.raise_for_status()
        userinfo = userinfo_resp.json()

        # Extract user profile
        username = userinfo.get("preferred_username") or userinfo.get("email") or userinfo.get("sub")
        email = userinfo.get("email")

        # 3. Synchronize user in database
        async with AsyncSessionLocal() as session:
            stmt = select(UserModel).where(UserModel.username == username)
            res = await session.execute(stmt)
            user = res.scalar_one_or_none()

            if not user:
                user = UserModel(
                    username=username,
                    email=email,
                    auth_provider="authentik",
                    is_active=True,
                    is_admin=True,
                    created_at=utcnow()
                )
                session.add(user)
            else:
                user.email = email
                user.auth_provider = "authentik"

            session.add(AuditLogModel(
                host_id="system",
                level="INFO",
                message=f"Authentik SSO Login erfolgreich für '{username}'."
            ))
            await session.commit()
            await session.refresh(user)

        jwt_token = create_access_token({
            "sub": user.username,
            "user_id": user.id,
            "is_admin": user.is_admin,
            "auth_provider": "authentik"
        })

        resp = RedirectResponse(url="/", status_code=302)
        resp.set_cookie(
            key=COOKIE_NAME,
            value=jwt_token,
            httponly=True,
            samesite="lax",
            max_age=settings.jwt_expire_hours * 3600
        )
        return resp

    except Exception as e:
        logger.error(f"Authentik SSO Callback Error: {e}")
        return RedirectResponse(url=f"/login?error=Authentik-Fehler:+{str(e)}", status_code=302)

@router.get("/auth/logout")
@router.post("/auth/logout")
async def logout():
    resp = RedirectResponse(url="/login", status_code=302)
    resp.delete_cookie(COOKIE_NAME)
    return resp

@router.get("/auth/me")
async def get_current_user_info(request: Request):
    user = get_current_user_from_request(request)
    if not user:
        raise HTTPException(status_code=401, detail="Nicht angemeldet.")
    return {
        "username": user.get("sub"),
        "is_admin": user.get("is_admin", False),
        "auth_provider": user.get("auth_provider", "local")
    }
