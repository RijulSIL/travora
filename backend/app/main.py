import asyncio
import logging
import tempfile
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse

from app.api.v1 import api_router
from app.api.v1.health import router as health_router
from app.core.admin_bootstrap import ensure_admin_user
from app.core.config import settings
from app.core.database import engine
from app.core.db_bootstrap import (
    ensure_database_exists,
    run_migrations_to_head,
    run_seed,
)
from app.core.ist_json import ISTJSONResponse

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Every time in the API's JSON is labelled IST ("+05:30"), so browsers anywhere read it right.
app = FastAPI(title="Travora API", version="0.1.0", default_response_class=ISTJSONResponse)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """Headers that are safe on every API reply: browsers must not guess a file's type from its
    bytes (uploads are served with a fixed type), and links out of the API send no referrer
    (agent links carry their token in the URL)."""
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    return response


# Big JSON lists (All Requests, claims, reports) go out compressed; small replies aren't worth it.
app.add_middleware(GZipMiddleware, minimum_size=1000)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(
    _request: Request, exc: RequestValidationError
) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(exc.errors())})


@app.exception_handler(Exception)
async def unhandled_exception_handler(_request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled API error", exc_info=exc)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


# Held open for the life of the worker that runs the background jobs (see _claim_background_jobs).
_background_jobs_lock = None


def _claim_background_jobs() -> bool:
    """Whether this process should run the background jobs.

    Every uvicorn worker runs startup, so with --workers 2 each started its own copy of the jobs
    and every reminder / report / release email went out twice. The workers share a lock file:
    the first to start takes it and runs the jobs, the others only serve requests. The OS drops
    the lock when that worker exits, so the worker uvicorn starts in its place takes over.
    """
    global _background_jobs_lock
    try:
        import fcntl
    except ImportError:  # Windows (local dev): a single process, nothing to share the jobs with.
        return True
    path = Path(tempfile.gettempdir()) / f"travora-background-jobs-{settings.db_name}.lock"
    handle = open(path, "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return False
    _background_jobs_lock = handle
    return True


async def _run_monitors():
    from app.core.database import AsyncSessionLocal
    from app.services.ceo_repeat_skip import skip_repeat_ceo_steps
    from app.services.finance_reporting_service import run_scheduled_reports
    from app.services.no_manager_release import release_steps_without_manager
    from app.services.policy_engine import archive_replaced_policy_versions_job
    from app.services.self_booked_travel_service import remind_pending_ticket_uploads
    from app.services.trip_claim_reminders import remind_trip_claim_deadlines
    from app.services.workflow_service import process_auto_approvals, release_travel_requests_from_admin_steps
    from app.workers.advance_monitor import monitor_advances
    from app.workers.sla_monitor import monitor_slas

    async def run_hourly():
        while True:
            try:
                async with AsyncSessionLocal() as db:
                    await monitor_advances(db)
                async with AsyncSessionLocal() as db:
                    await archive_replaced_policy_versions_job(db)
            except Exception as e:
                logger.error(f"Error in hourly background monitors: {e}")
            # Its own try, so a failure above never stops the reminders (or the other way round).
            try:
                async with AsyncSessionLocal() as db:
                    await remind_pending_ticket_uploads(db)
            except Exception as e:
                logger.error(f"Error in ticket upload reminders: {e}")
            # Travel requests still waiting on an Admin step from before admins stopped approving
            # trips move on (the first run, at startup, finds them; later ones find nothing).
            try:
                async with AsyncSessionLocal() as db:
                    await release_travel_requests_from_admin_steps(db)
            except Exception as e:
                logger.exception(f"Error releasing travel requests from Admin steps: {e}")
            # Requests waiting on a Manager step for someone with no manager move on: to the next
            # step, or to HRBP when it's the last (no_manager_release).
            try:
                async with AsyncSessionLocal() as db:
                    await release_steps_without_manager(db)
            except Exception as e:
                logger.exception(f"Error moving Manager steps of people with no manager: {e}")
            # Requests waiting on the CEO's step though the CEO already approved an earlier one
            # (e.g. as the employee's manager) move on (ceo_repeat_skip).
            try:
                async with AsyncSessionLocal() as db:
                    await skip_repeat_ceo_steps(db)
            except Exception as e:
                logger.exception(f"Error skipping repeat CEO steps: {e}")
            await asyncio.sleep(3600)  # Run every hour

    async def run_sla_monitor():
        # Frequent enough that a breached SLA passes on within a few minutes of being due, and the
        # daily 10 am approval reminders go out at about 10:00.
        while True:
            try:
                async with AsyncSessionLocal() as db:
                    await monitor_slas(db)
            except Exception as e:
                logger.error(f"Error in SLA monitor: {e}")
            # Trip claim deadline emails: day 14 and day 29 after a trip, at about 10:00 IST.
            try:
                async with AsyncSessionLocal() as db:
                    await remind_trip_claim_deadlines(db)
            except Exception as e:
                logger.exception(f"Error in trip claim deadline reminders: {e}")
            await asyncio.sleep(300)

    async def run_frequent():
        while True:
            try:
                async with AsyncSessionLocal() as db:
                    await process_auto_approvals(db)
            except Exception as e:
                logger.error(f"Error in frequent background monitors: {e}")
            await asyncio.sleep(10)  # Run every 10 seconds

    async def run_scheduled_reports_loop():
        while True:
            try:
                async with AsyncSessionLocal() as db:
                    await run_scheduled_reports(db)
            except Exception as e:
                logger.error(f"Error in scheduled reports monitor: {e}")
            await asyncio.sleep(60)  # Check for due schedules every minute

    asyncio.create_task(run_hourly())
    asyncio.create_task(run_sla_monitor())
    asyncio.create_task(run_frequent())
    asyncio.create_task(run_scheduled_reports_loop())

@app.on_event("startup")
async def on_startup() -> None:
    await ensure_database_exists()
    await run_migrations_to_head()
    await run_seed()
    await ensure_admin_user()
    if not settings.login_otp_enabled:
        logger.warning("LOGIN_OTP_ENABLED is false: signing in skips the emailed OTP. For testing only.")
    # The built-in defaults are public (they're in the code): anyone could sign tokens with the
    # default key or sign in with the default admin password. Loud, but the app still starts.
    if settings.secret_key == "change-me-in-production":
        logger.warning("SECURITY: SECRET_KEY is the built-in default. Set your own long random SECRET_KEY in .env.")
    if not settings.encryption_key:
        logger.warning("SECURITY: ENCRYPTION_KEY is not set; bank details use a key made from SECRET_KEY.")
    if settings.admin_password == "ChangeMe!123":
        logger.warning("SECURITY: ADMIN_PASSWORD is the built-in default. Set a strong ADMIN_PASSWORD in .env.")
    if _claim_background_jobs():
        logger.info("Background jobs run in this worker")
        asyncio.create_task(_run_monitors())
    else:
        logger.info("Background jobs already run in another worker; this one only serves requests")


@app.on_event("shutdown")
async def on_shutdown() -> None:
    from app.services.notification_service import send_waiting_emails

    await send_waiting_emails()  # emails still gathering their role group go out first
    # Close pool before the event loop stops (avoids aiomysql "Event loop is closed" on --reload).
    await engine.dispose()


app.include_router(health_router)
app.include_router(api_router, prefix=settings.api_v1_prefix)
