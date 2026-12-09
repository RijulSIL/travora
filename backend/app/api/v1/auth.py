from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.rbac import get_current_claims
from app.core.timezone import now_ist
from app.models.auth import User
from app.schemas.common import (
    ChangePasswordConfirm,
    ChangePasswordRequestOTP,
    ForgotPasswordRequest,
    LoginRequest,
    MFAVerifyRequest,
    MicrosoftLoginRequest,
    ResetPasswordRequest,
    SetInitialPasswordRequest,
    TokenResponse,
)
from app.services.auth_service import (
    authenticate_user,
    confirm_password_change,
    confirm_password_reset,
    create_access_token,
    create_mfa_token,
    create_refresh_token,
    create_trusted_device_token,
    end_sessions,
    generate_and_send_login_otp,
    hash_password,
    is_trusted_device,
    request_password_change_otp,
    request_password_reset_otp,
    revoke_refresh_token,
    rotate_refresh_token,
    verify_login_otp,
)
from app.services.microsoft_auth_service import (
    MICROSOFT_ONLY,
    find_microsoft_user,
    microsoft_login_config,
    password_login_allowed,
    verify_id_token,
)
from app.services.welcome_service import TEMPORARY_PASSWORD

router = APIRouter(prefix="/auth", tags=["auth"])


def _microsoft_only() -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=MICROSOFT_ONLY)


async def _require_password_login(user_id: int, db: AsyncSession) -> None:
    """Changing a password is refused once passwords are off for this person (Microsoft only)."""
    user = await db.get(User, user_id)
    if user is not None and not password_login_allowed(user.email):
        raise _microsoft_only()


@router.get("/login-options")
async def login_options() -> dict:
    """What the login page shows: the Microsoft button (with what it needs to start a sign-in) when
    that's set up, and whether the email + password form is shown to everyone."""
    return {"microsoft": microsoft_login_config(), "password_login": password_login_allowed(None)}


@router.post("/forgot-password")
async def forgot_password(
    payload: ForgotPasswordRequest,
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    # Same answer when passwords are off for this email, so it tells nobody which emails exist.
    if password_login_allowed(payload.email):
        await request_password_reset_otp(payload.email, db)
    return {"message": "If an account with that email exists, an OTP has been sent."}


@router.post("/reset-password")
async def reset_password(
    payload: ResetPasswordRequest,
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    if not password_login_allowed(payload.email):
        raise _microsoft_only()
    await confirm_password_reset(payload.email, payload.otp_code, payload.new_password, db)
    return {"message": "Password successfully reset."}


@router.post("/change-password/request-otp")
async def change_password_request_otp(
    payload: ChangePasswordRequestOTP,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    await _require_password_login(int(claims["sub"]), db)
    await request_password_change_otp(int(claims["sub"]), payload.current_password, db)
    return {"message": "OTP sent to your email."}


@router.post("/change-password/confirm")
async def change_password_confirm(
    payload: ChangePasswordConfirm,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
    refresh_token: str | None = Cookie(default=None),
    x_refresh_token: str | None = Header(default=None),
) -> dict[str, str]:
    await _require_password_login(int(claims["sub"]), db)
    # Other sessions are signed out; this one (its refresh token) stays.
    await confirm_password_change(
        int(claims["sub"]),
        payload.otp_code,
        payload.new_password,
        db,
        keep_refresh_tokens=(refresh_token, x_refresh_token),
    )
    return {"message": "Password successfully changed."}


@router.post("/set-initial-password")
async def set_initial_password(
    payload: SetInitialPasswordRequest,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
    refresh_token: str | None = Cookie(default=None),
    x_refresh_token: str | None = Header(default=None),
) -> dict[str, str]:
    """First sign-in: someone still on the temporary password sets their own (they've just signed
    in with it and the emailed code, so no further check is needed). Only while they still have to.
    Anyone else signed in with the temporary password is signed out; this session stays."""
    user = await db.get(User, int(claims["sub"]))
    if user is None or not user.is_active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    if not password_login_allowed(user.email):
        raise _microsoft_only()
    if not user.must_change_password:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Your password is already set — change it from your profile"
        )
    if payload.new_password == TEMPORARY_PASSWORD:
        raise HTTPException(
            status_code=422, detail="Choose a password other than the temporary one"
        )
    user.hashed_password = hash_password(payload.new_password)
    user.must_change_password = False
    await end_sessions(user, db, (refresh_token, x_refresh_token))
    await db.commit()
    return {"message": "Password set."}


def _set_refresh_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key="refresh_token",
        value=token,
        httponly=True,
        samesite=settings.refresh_cookie_samesite,
        secure=settings.refresh_cookie_secure,
        max_age=settings.refresh_token_expire_days * 24 * 60 * 60,
        path="/",
    )


def _set_device_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key="device_token",
        value=token,
        httponly=True,
        samesite=settings.refresh_cookie_samesite,
        secure=settings.refresh_cookie_secure,
        max_age=settings.trusted_device_expire_days * 24 * 60 * 60,
        path="/",
    )


@router.post("/login")
async def login(
    payload: LoginRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    device_token: str | None = Cookie(default=None),
) -> dict:
    if not password_login_allowed(payload.email):
        raise _microsoft_only()
    user = await authenticate_user(payload.email, payload.password, db)

    # Skip the OTP when it's switched off (LOGIN_OTP_ENABLED=false, for testing) or this device has
    # already stepped up within the trust window.
    if not settings.login_otp_enabled or await is_trusted_device(user.id, device_token, db):
        refresh_token = await create_refresh_token(user.id, db)
        user.last_login_at = now_ist()
        await db.commit()
        access_token = create_access_token(user.id, user.role, mfa_verified=True)
        _set_refresh_cookie(response, refresh_token)
        return {
            "access_token": access_token,
            "token_type": "bearer",
            "user": {
                "id": user.id,
                "email": user.email,
                "full_name": user.full_name,
                "role": user.role.value,
            },
            "refresh_token": refresh_token,
        }

    # Generate and send OTP for MFA
    await generate_and_send_login_otp(user, db)
    mfa_token = create_mfa_token(user.id)

    # Return 202 Accepted, indicating step-up is required
    response.status_code = status.HTTP_202_ACCEPTED
    return {
        "mfa_required": True,
        "mfa_token": mfa_token,
        "message": "OTP sent to email"
    }


@router.post("/login/verify-otp", response_model=TokenResponse)
async def verify_otp(
    payload: MFAVerifyRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> dict:
    from jose import jwt
    try:
        claims = jwt.decode(payload.mfa_token, settings.secret_key, algorithms=[settings.algorithm])
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid MFA token") from exc
        
    if claims.get("type") != "mfa":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token type")
        
    user_id = int(claims["sub"])
    
    await verify_login_otp(user_id, payload.otp_code, db)
    
    from app.models.auth import User
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")
        
    refresh_token = await create_refresh_token(user.id, db)
    device_token = await create_trusted_device_token(user.id, db)
    user.last_login_at = now_ist()
    await db.commit()

    # Since MFA is now verified for this session, we set mfa_verified to True
    access_token = create_access_token(user.id, user.role, mfa_verified=True)
    _set_refresh_cookie(response, refresh_token)
    _set_device_cookie(response, device_token)

    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user": {
            "id": user.id,
            "email": user.email,
            "full_name": user.full_name,
            "role": user.role.value,
        },
        "refresh_token": refresh_token,
    }



@router.post("/microsoft", response_model=TokenResponse)
async def microsoft_login(
    payload: MicrosoftLoginRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Sign in with Microsoft: the browser's Microsoft ID token in, a Travora session out — only for
    someone who already has an active account. Microsoft did the checking (its own MFA included),
    so there's no emailed code."""
    claims = await verify_id_token(payload.id_token, payload.nonce)
    user = await find_microsoft_user(claims, db)
    if user.must_change_password:
        # Still on the temporary password from the welcome email: they don't need a password now,
        # and the temporary one (the same for everyone) stops working.
        user.hashed_password = None
        user.must_change_password = False
    refresh_token = await create_refresh_token(user.id, db)
    user.last_login_at = now_ist()
    await db.commit()
    access_token = create_access_token(user.id, user.role, mfa_verified=True)
    _set_refresh_cookie(response, refresh_token)
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user": {
            "id": user.id,
            "email": user.email,
            "full_name": user.full_name,
            "role": user.role.value,
        },
        "refresh_token": refresh_token,
    }


@router.post("/refresh", response_model=TokenResponse)
async def refresh_access_token(
    response: Response,
    refresh_token: str | None = Cookie(default=None),
    x_refresh_token: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> dict:
    token = refresh_token or x_refresh_token
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing refresh token")



    new_refresh, user = await rotate_refresh_token(token, db)
    await db.commit()
    _set_refresh_cookie(response, new_refresh)
    # A refresh token is only ever issued at the end of a full login (Microsoft, password + OTP, or
    # password alone when OTP is switched off), so the session it renews was already verified.
    access_token = create_access_token(user.id, user.role, mfa_verified=True)
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user": {
            "id": user.id,
            "email": user.email,
            "full_name": user.full_name,
            "role": user.role.value,
        },
        "refresh_token": new_refresh,
    }


@router.post("/logout")
async def logout(
    response: Response,
    refresh_token: str | None = Cookie(default=None),
    x_refresh_token: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    # The app keeps the refresh token both as a cookie and in the X-Refresh-Token header (from
    # local storage); they can differ, so cancel both — otherwise one keeps working after logout.
    tokens = {t for t in (refresh_token, x_refresh_token) if t}
    for token in tokens:
        await revoke_refresh_token(token, db)
    if tokens:
        await db.commit()
    response.delete_cookie("refresh_token", samesite=settings.refresh_cookie_samesite)
    return {"status": "ok"}
