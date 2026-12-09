"""Sign in with Microsoft (Entra ID), for one tenant.

The browser does the Microsoft sign-in itself (authorization code + PKCE on the app registration's
"Single-page application" platform, so there's no client secret) and sends us the ID token it got.
We check that the token really was signed by Microsoft for our tenant and our app, then let the
person in only if they already have an active Travora account. Nobody is created here.
"""

import time

import httpx
from fastapi import HTTPException, status
from jose import JWTError, jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.auth import User

MICROSOFT_ONLY = "Sign in with your Microsoft work account. Passwords aren't used any more."
_INVALID = "That Microsoft sign-in couldn't be checked. Please try again."


def _tenant() -> str:
    return settings.microsoft_tenant_id.strip().lower()


def _client() -> str:
    return settings.microsoft_client_id.strip()


def microsoft_configured() -> bool:
    return bool(_tenant() and _client())


def microsoft_login_config() -> dict | None:
    """What the login page needs to start a Microsoft sign-in (neither value is a secret)."""
    if not microsoft_configured():
        return None
    return {
        "tenant_id": _tenant(),
        "client_id": _client(),
        "domain_hint": settings.microsoft_domain_hint.strip() or None,
    }


def password_login_allowed(email: str | None) -> bool:
    """Whether this email may sign in (or reset / change a password) with a password. Always, while
    PASSWORD_LOGIN_ENABLED is on or Microsoft sign-in isn't set up; otherwise only the ADMIN_EMAIL
    account, the backup way in if Microsoft sign-in ever breaks. None: everyone, i.e. is the
    password form shown on the login page."""
    if settings.password_login_enabled or not microsoft_configured():
        return True
    admin = settings.admin_email.strip().lower()
    return bool(admin) and (email or "").strip().lower() == admin


# Microsoft's signing keys for the tenant, kept for a while. A token signed with a key we don't
# have makes us fetch them again at once (Microsoft rolls its keys over), but at most once a minute.
_KEYS_TTL_SECONDS = 6 * 60 * 60
_KEYS_MIN_REFETCH_SECONDS = 60
_keys: list[dict] = []
_keys_tenant = ""
_keys_fetched_at = 0.0


async def _signing_keys(refetch: bool = False) -> list[dict]:
    global _keys, _keys_tenant, _keys_fetched_at
    tenant = _tenant()
    age = time.monotonic() - _keys_fetched_at
    if _keys and _keys_tenant == tenant:
        if not refetch and age < _KEYS_TTL_SECONDS:
            return _keys
        if refetch and age < _KEYS_MIN_REFETCH_SECONDS:
            return _keys
    url = f"https://login.microsoftonline.com/{tenant}/discovery/v2.0/keys"
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(url)
            response.raise_for_status()
            keys = response.json().get("keys") or []
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Couldn't reach Microsoft to check your sign-in. Try again in a minute.",
        ) from exc
    _keys, _keys_tenant, _keys_fetched_at = keys, tenant, time.monotonic()
    return keys


def _key_for(keys: list[dict], kid: str | None) -> dict | None:
    return next((k for k in keys if kid and k.get("kid") == kid), None)


def _refuse(detail: str = _INVALID, code: int = status.HTTP_401_UNAUTHORIZED) -> HTTPException:
    return HTTPException(status_code=code, detail=detail)


async def verify_id_token(id_token: str, nonce: str | None) -> dict:
    """The token's claims, once it's shown to be a current Microsoft ID token for our app and tenant
    (and for this sign-in, when the nonce the browser made for it is given)."""
    if not microsoft_configured():
        raise _refuse("Sign in with Microsoft isn't set up.", status.HTTP_404_NOT_FOUND)
    try:
        kid = jwt.get_unverified_header(id_token).get("kid")
    except JWTError:
        raise _refuse() from None
    key = _key_for(await _signing_keys(), kid) or _key_for(await _signing_keys(refetch=True), kid)
    if key is None:
        raise _refuse()
    try:
        claims = jwt.decode(
            id_token,
            key,
            algorithms=["RS256"],
            audience=_client(),
            issuer=f"https://login.microsoftonline.com/{_tenant()}/v2.0",
            # at_hash would need the access token, which isn't sent; a little leeway for clocks.
            options={"verify_at_hash": False, "leeway": 120},
        )
    except JWTError:
        raise _refuse() from None
    if str(claims.get("tid") or "").lower() != _tenant() or not claims.get("oid"):
        raise _refuse()
    if nonce is not None and claims.get("nonce") != nonce:
        raise _refuse()
    return claims


def _emails(claims: dict) -> list[str]:
    """The emails the token names, most likely first. preferred_username is usually the person's
    sign-in name (UPN), which may differ from their mailbox address."""
    found: list[str] = []
    for name in ("email", "preferred_username", "upn"):
        value = str(claims.get(name) or "").strip().lower()
        if "@" in value and value not in found:
            found.append(value)
    return found


async def find_microsoft_user(claims: dict, db: AsyncSession) -> User:
    """Their existing Travora account: the one already linked to this Microsoft account, else the
    one with its email (which then gets linked). Refused if there's none or it's inactive.
    Doesn't commit."""
    oid = str(claims["oid"])
    emails = _emails(claims)
    user = (
        await db.execute(select(User).where(User.microsoft_oid == oid, User.deleted_at.is_(None)))
    ).scalar_one_or_none()
    if user is None and emails:
        matches = (
            await db.execute(select(User).where(User.email.in_(emails), User.deleted_at.is_(None)))
        ).scalars().all()
        by_email = {u.email.strip().lower(): u for u in matches}
        user = next((by_email[e] for e in emails if e in by_email), None)
        if user is not None:
            if user.microsoft_oid and user.microsoft_oid != oid:
                raise _refuse(
                    "Your Travora account is linked to a different Microsoft account. Ask your IT admin.",
                    status.HTTP_403_FORBIDDEN,
                )
            user.microsoft_oid = oid
    if user is None:
        who = emails[0] if emails else "this Microsoft account"
        raise _refuse(
            f"There's no Travora account for {who}. Ask HR or your IT admin to add you.",
            status.HTTP_403_FORBIDDEN,
        )
    if not user.is_active:
        raise _refuse(
            "Your Travora account is inactive. Ask HR or your IT admin.", status.HTTP_403_FORBIDDEN
        )
    return user
