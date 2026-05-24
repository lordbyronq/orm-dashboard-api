"""
WorkOS AuthKit integration for the ORM Dashboard API.

Secrets are loaded from environment variables by app.config.Settings. This
module never hardcodes API keys or client secrets.
"""

from dataclasses import dataclass
import secrets
from typing import Optional
from urllib.parse import urlparse

from fastapi import Cookie, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import RedirectResponse

from ..config import settings

try:
    from workos import WorkOSClient
except ImportError:  # pragma: no cover - allows startup before dependency install
    WorkOSClient = None


OAUTH_STATE_COOKIE = "wos_oauth_state"
RETURN_TO_COOKIE = "wos_return_to"


@dataclass
class AuthenticatedUser:
    """Minimal user shape exposed to protected API routes."""

    id: str
    email: str
    first_name: Optional[str] = None
    last_name: Optional[str] = None

    @property
    def display_name(self) -> str:
        full_name = " ".join(
            part for part in [self.first_name, self.last_name] if part
        ).strip()
        return full_name or self.email


def auth_cookie_secure() -> bool:
    """Secure cookies are required in production, but break localhost HTTP."""

    return settings.environment.lower() not in {"development", "local", "test"}


def auth_is_active() -> bool:
    """Auth protects routes only when intentionally enabled and configured."""

    return settings.auth_enabled and settings.workos_auth_configured


def get_workos_client():
    if WorkOSClient is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="WorkOS SDK is not installed. Run `pip install -r requirements.txt`.",
        )

    if not settings.workos_auth_configured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="WorkOS auth is not configured. Check WORKOS_* environment variables.",
        )

    return WorkOSClient(
        api_key=settings.workos_api_key,
        client_id=settings.workos_client_id,
    )


def safe_return_to(value: Optional[str]) -> str:
    """Allow only local paths or configured frontend URLs as post-login targets."""

    if not value:
        return settings.workos_post_login_redirect

    if value.startswith("/") and not value.startswith("//"):
        return value

    parsed = urlparse(value)
    allowed_hosts = {
        urlparse(settings.workos_post_login_redirect).netloc,
        urlparse(settings.workos_post_logout_redirect).netloc,
        *(urlparse(origin).netloc for origin in settings.allowed_origins),
    }
    if parsed.scheme in {"http", "https"} and parsed.netloc in allowed_hosts:
        return value

    return settings.workos_post_login_redirect


def user_from_workos(user) -> AuthenticatedUser:
    return AuthenticatedUser(
        id=getattr(user, "id", ""),
        email=getattr(user, "email", ""),
        first_name=getattr(user, "first_name", None),
        last_name=getattr(user, "last_name", None),
    )


async def login(return_to: Optional[str] = Query(default=None)):
    """Redirect the browser to WorkOS AuthKit."""

    client = get_workos_client()
    oauth_state = secrets.token_urlsafe(32)
    authorization_url = client.user_management.get_authorization_url(
        provider="authkit",
        redirect_uri=settings.workos_redirect_uri,
        state=oauth_state,
    )

    response = RedirectResponse(authorization_url, status_code=status.HTTP_302_FOUND)
    response.set_cookie(
        OAUTH_STATE_COOKIE,
        oauth_state,
        httponly=True,
        secure=auth_cookie_secure(),
        samesite="lax",
        max_age=600,
    )
    response.set_cookie(
        RETURN_TO_COOKIE,
        safe_return_to(return_to),
        httponly=True,
        secure=auth_cookie_secure(),
        samesite="lax",
        max_age=600,
    )
    return response


async def callback(
    response: Response,
    code: str = Query(...),
    state: Optional[str] = Query(default=None),
    expected_state: Optional[str] = Cookie(default=None, alias=OAUTH_STATE_COOKIE),
    return_to: Optional[str] = Cookie(default=None, alias=RETURN_TO_COOKIE),
):
    """Exchange the WorkOS authorization code for a sealed session cookie."""

    if not expected_state or not state or not secrets.compare_digest(state, expected_state):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid OAuth state. Start the login flow again.",
        )

    client = get_workos_client()

    try:
        auth_response = client.user_management.authenticate_with_code(
            code=code,
            session={
                "seal_session": True,
                "cookie_password": settings.workos_cookie_password,
            },
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="WorkOS authentication failed.",
        ) from exc

    redirect = RedirectResponse(
        safe_return_to(return_to),
        status_code=status.HTTP_302_FOUND,
    )
    redirect.set_cookie(
        settings.workos_cookie_name,
        auth_response.sealed_session,
        httponly=True,
        secure=auth_cookie_secure(),
        samesite="lax",
    )
    redirect.delete_cookie(OAUTH_STATE_COOKIE)
    redirect.delete_cookie(RETURN_TO_COOKIE)
    return redirect


async def load_current_user(
    sealed_session: Optional[str] = Cookie(default=None, alias=settings.workos_cookie_name),
) -> Optional[AuthenticatedUser]:
    """Load the current WorkOS user from the sealed session cookie."""

    if not auth_is_active():
        return AuthenticatedUser(
            id="demo-user",
            email="demo@local",
            first_name="Demo",
            last_name="User",
        )

    if not sealed_session:
        return None

    client = get_workos_client()
    try:
        session = client.user_management.load_sealed_session(
            sealed_session=sealed_session,
            cookie_password=settings.workos_cookie_password,
        )
        auth_response = session.authenticate()
    except Exception:
        return None

    if not auth_response.authenticated or not auth_response.user:
        return None

    return user_from_workos(auth_response.user)


async def require_auth(
    current_user: Optional[AuthenticatedUser] = Depends(load_current_user),
) -> AuthenticatedUser:
    """FastAPI dependency for protected dashboard routes."""

    if current_user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )
    return current_user


async def me(current_user: Optional[AuthenticatedUser] = Depends(load_current_user)):
    if current_user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )

    return {
        "authenticated": True,
        "user": {
            "id": current_user.id,
            "email": current_user.email,
            "first_name": current_user.first_name,
            "last_name": current_user.last_name,
            "display_name": current_user.display_name,
        },
    }


async def logout(
    request: Request,
    sealed_session: Optional[str] = Cookie(default=None, alias=settings.workos_cookie_name),
):
    """End the local session and redirect to WorkOS logout when possible."""

    redirect_url = settings.workos_post_logout_redirect

    if auth_is_active() and sealed_session:
        try:
            client = get_workos_client()
            session = client.user_management.load_sealed_session(
                sealed_session=sealed_session,
                cookie_password=settings.workos_cookie_password,
            )
            redirect_url = session.get_logout_url()
        except Exception:
            redirect_url = settings.workos_post_logout_redirect

    response = RedirectResponse(redirect_url, status_code=status.HTTP_302_FOUND)
    response.delete_cookie(settings.workos_cookie_name)
    response.delete_cookie(OAUTH_STATE_COOKIE)
    response.delete_cookie(RETURN_TO_COOKIE)
    return response
