from functools import lru_cache
from urllib.parse import quote_plus

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    db_host: str = "localhost"
    db_port: int = 3306
    db_user: str = "root"
    db_password: str = ""
    db_name: str = "trp"
    db_create_if_missing: bool = True

    admin_email: str = "admin@local"
    admin_password: str = "ChangeMe!123"
    admin_full_name: str = "System Administrator"

    secret_key: str = "change-me-in-production"
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 7
    reset_password_token_expire_hours: int = 1
    otp_expire_minutes: int = 10
    # Emailed sign-in code (OTP). True: asked for at login (unless the device is trusted). False:
    # signing in needs only email + password — for quick local testing only, never in production.
    login_otp_enabled: bool = True
    trusted_device_expire_days: int = 30
    refresh_cookie_secure: bool = False
    refresh_cookie_samesite: str = "lax"
    # Sign in with Microsoft (Entra ID): the app registration's Directory (tenant) ID and
    # Application (client) ID. With both set the login page shows "Sign in with Microsoft"; only
    # people who already have an active Travora account get in (microsoft_auth_service).
    microsoft_tenant_id: str = ""
    microsoft_client_id: str = ""
    # Sent to Microsoft as domain_hint, so it goes straight to the company's sign-in. Empty: not sent.
    microsoft_domain_hint: str = "adventz.com"
    # Email + password sign-in (with its emailed code). False: Microsoft only, except the
    # ADMIN_EMAIL account, kept as a backup sign-in at /login?password=1. Ignored (passwords stay
    # on) while Microsoft sign-in isn't set up, so nobody is ever locked out by it.
    password_login_enabled: bool = True
    encryption_key: str | None = None
    cors_origins: str | list[str] = "http://localhost:3000"

    # Uploaded files: STORAGE_BACKEND=local keeps them on this server's disk, in the *_storage_dir
    # folders below; STORAGE_BACKEND=s3 keeps new ones in the private bucket S3_BUCKET, and files
    # already on the disk are still read from it (app/core/storage.py). S3 keys: leave them empty to
    # use boto3's own credentials (an IAM role / ~/.aws), or set an IAM user's keys.
    storage_backend: str = "local"
    s3_bucket: str | None = None
    s3_region: str | None = None
    s3_access_key_id: str | None = None
    s3_secret_access_key: str | None = None
    invoice_storage_dir: str = "storage/invoices"
    travel_ticket_storage_dir: str = "storage/travel_tickets"
    relocation_evidence_storage_dir: str = "storage/relocation_evidence"
    travel_id_proof_storage_dir: str = "storage/travel_id_proofs"
    # Each employee's cancelled cheque / passbook copy, for their claims' payments (bank_details_service).
    bank_proof_storage_dir: str = "storage/bank_proofs"
    boarding_pass_storage_dir: str = "storage/boarding_passes"
    # Proofs an IT admin attaches when editing someone's travel request or claim (admin_edit_service).
    admin_edit_proof_storage_dir: str = "storage/admin_edit_proofs"
    # Claim auto-approve (the Approval Matrix's "Auto-approve up to" amount and each manager's own
    # amount on My profile) is hidden for now (2026-11-19): while off, no claim is auto-approved and
    # the settings aren't shown. Their saved values are kept, so turning this on brings it back.
    auto_approve_enabled: bool = False
    # Notice a travel request needs, in calendar days before the trip: requested any later and it
    # needs a short-notice exception. 15 for every mode by default (2026-11-23); the Approval Matrix
    # setting wins. (travel_request_min_lead_working_days keeps its name for existing env files but
    # is calendar days now, like the other two.)
    travel_request_min_lead_working_days: int = 15
    flight_advance_booking_min_days: int = 15
    train_advance_booking_min_days: int = 15
    # Optional GSTN live validation.
    gstn_public_api_base: str | None = None
    gstn_http_timeout_seconds: float = 8.0

    # Live FX rate lookup for foreign-currency invoices (replaces asking Gemini to guess a
    # rate from "general knowledge"). Free, no API key required; set to empty to disable.
    fx_rate_api_base: str | None = "https://open.er-api.com/v6/latest"
    fx_http_timeout_seconds: float = 6.0

    # Optional: Gemini Developer API for invoice extraction (see invoice upload pipeline).
    gemini_api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    )
    gemini_invoice_model_primary: str = "gemini-2.5-flash"
    gemini_invoice_model_fallback: str = "gemini-2.0-flash"

    # Optional: train timetable ("IRCTC1") and flight schedules ("AeroDataBox") for the travel request
    # form, both on RapidAPI with one key. When set, trains and flights come from them instead of a
    # Gemini web search (see rail_timetable.py, flight_schedule.py); Gemini is the fallback.
    rapidapi_key: str | None = Field(default=None, validation_alias=AliasChoices("RAPIDAPI_KEY"))
    rapidapi_irctc_host: str = "irctc1.p.rapidapi.com"
    rapidapi_aerodatabox_host: str = "aerodatabox.p.rapidapi.com"

    # Transactional Email Notification System (SMTP)
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_password: str | None = None
    smtp_from_email: str = "noreply@trp.sil.com"
    # Display name shown next to the From address (e.g. "TRAVORA SI"). Leave empty for none.
    smtp_from_name: str = ""
    # Pause after each email when sending a batch (e.g. a CSV import's welcome emails), so the
    # mail server doesn't cut the connection. Set EMAIL_SEND_DELAY_SECONDS to change it.
    email_send_delay_seconds: float = 2.0
    # Where people open Travora — every link in an email (Sign in, open the claim, the travel
    # agent's booking link) starts with this. Required, with no default, so a server can't start
    # without it and quietly email out localhost links. Trailing slash is stripped.
    app_url: str = Field(default="", validate_default=True)

    api_v1_prefix: str = "/api/v1"

    @property
    def database_url(self) -> str:
        encoded_password = quote_plus(self.db_password)
        return (
            f"mysql+aiomysql://{self.db_user}:{encoded_password}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
        )

    @field_validator("cors_origins", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: str | list[str]) -> list[str]:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @field_validator("app_url")
    @classmethod
    def validate_app_url(cls, value: str) -> str:
        value = (value or "").strip().rstrip("/")
        if not value:
            raise ValueError(
                "APP_URL is not set. Add it to backend/.env as the address people open Travora at "
                "(e.g. APP_URL=https://travora.yourcompany.com, or http://localhost:3000 locally) — "
                "links in every email are built from it."
            )
        if not value.startswith(("http://", "https://")):
            raise ValueError(f"APP_URL must start with http:// or https:// (got {value!r}).")
        return value

    @field_validator("refresh_cookie_samesite")
    @classmethod
    def validate_refresh_cookie_samesite(cls, value: str) -> str:
        normalized = value.lower()
        if normalized not in {"lax", "strict", "none"}:
            raise ValueError("refresh_cookie_samesite must be one of: lax, strict, none")
        return normalized


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
