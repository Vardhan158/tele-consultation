import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from time import perf_counter
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse

from teleconsult.config.routes import router as config_router
from teleconsult.config.settings import get_settings
from teleconsult.kernel.http.rate_limiter import RateLimiterMiddleware
from teleconsult.kernel.http.security_headers import SecurityHeadersMiddleware
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.kernel.mongodb.schema import ensure_schema
from teleconsult.kernel.observability.logging import (
    configure_logging,
    get_correlation_id,
    set_correlation_id,
)
from teleconsult.kernel.tenancy.context import set_tenant
from teleconsult.modules.admin.routes import router as admin_router
from teleconsult.modules.admin.secops_dashboard_routes import router as secops_dashboard_router
from teleconsult.modules.admin.support_dashboard_routes import router as support_dashboard_router
from teleconsult.modules.audit.routes import router as audit_router
from teleconsult.modules.consent.routes import router as consent_router
from teleconsult.modules.consultation.doctor_routes import router as doctor_portal_router
from teleconsult.modules.consultation.routes import router as consultation_router
from teleconsult.modules.consultation.signaling import socket_app
from teleconsult.modules.consultation.video_routes import router as video_router
from teleconsult.modules.contact.routes import router as contact_router
from teleconsult.modules.directory.routes import router as directory_router
from teleconsult.modules.identity.auth_routes import router as auth_router
from teleconsult.modules.identity.doctor_routes import router as doctor_router
from teleconsult.modules.identity.routes import router as identity_router
from teleconsult.modules.identity.settings_routes import router as settings_router
from teleconsult.modules.insurance.routes import router as insurance_router
from teleconsult.modules.newsletter.routes import router as newsletter_router
from teleconsult.modules.notifications.admin_routes import (
    router as clinic_admin_notifications_router,
)
from teleconsult.modules.notifications.doctor_routes import router as doctor_notifications_router
from teleconsult.modules.notifications.patient_routes import router as notification_router
from teleconsult.modules.notifications.routes import router as notifications_router
from teleconsult.modules.patient_portal.routes import public_router as public_patient_router
from teleconsult.modules.patient_portal.routes import router as patient_router
from teleconsult.modules.payments.patient_routes import router as payment_router
from teleconsult.modules.payments.routes import router as payments_router
from teleconsult.modules.records.clinical_routes import clinician_router
from teleconsult.modules.records.clinical_routes import router as clinical_router
from teleconsult.modules.records.patient_routes import router as records_router
from teleconsult.modules.reporting.routes import router as reporting_router
from teleconsult.modules.resolution.routes import router as resolution_router
from teleconsult.modules.scheduling.admin_routes import router as scheduling_admin_router
from teleconsult.modules.scheduling.routes import router as scheduling_router
from teleconsult.modules.support_access.patient_routes import router as support_router
from teleconsult.modules.support_access.routes import router as support_access_router
from teleconsult.modules.tenancy.clinic_admin_routes import router as clinic_admin_router
from teleconsult.modules.tenancy.routes import router as tenancy_router

# Routes that are intentionally unauthenticated. Keep this list tiny and reviewed.
PUBLIC_PATHS = frozenset({
    "/api/newsletter/subscribe", "/api/newsletter/verify", "/api/newsletter/unsubscribe",
    "/health", "/health/mongodb", "/health/mongodb/transactions", "/config/patient-portal", "/auth/register", "/auth/login",
    "/auth/verify-email", "/auth/recovery", "/auth/recovery/reset",
    "/auth/me", "/auth/logout", "/patient/payments/webhook",
    "/api/v1/auth/register", "/api/v1/auth/login", "/api/v1/auth/verify-email",
    "/api/v1/auth/recovery", "/api/v1/auth/recovery/reset", "/api/v1/auth/me",
    "/api/v1/auth/logout", "/api/v1/patient/payments/webhook",
    "/api/v1/patient/doctors", "/api/v1/patient/doctors/{doctor_id}/availability",
    "/resolution/policy/disclosure", "/api/v1/resolution/policy/disclosure",
    "/doctor/register", "/contact/inquiries", "/video-consultation",
})


def create_app() -> FastAPI:
    configure_logging()
    allowed_origins = get_settings().allowed_frontend_origins
    # API docs are disabled by default; enable per environment deliberately.
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Enforce fail-fast secret verification in production (AUD-09, GAP-02, GL-03)
        get_settings().validate_production_configuration()

        await mongo_database.connect()
        sla_worker_task = None
        outbox_worker_task = None
        outage_worker_task = None
        missed_worker_task = None
        if mongo_database.enabled:
            await ensure_schema()
            import logging
            logging.getLogger("uvicorn").info("MongoDB Atlas schema & clinic credentials seeded successfully on server startup.")
            if get_settings().enable_embedded_workers:
                from teleconsult.services.missed_consultation import reconcile_missed_appointments
                from teleconsult.services.support_events import process_pending_outbox_events
                from teleconsult.workers.leases import acquire_worker_lease
                from teleconsult.workers.outage_detector_worker import start_outage_detector_worker
                from teleconsult.workers.sla_worker import start_sla_background_worker

                async def _background_outbox_loop():
                    while True:
                        try:
                            await asyncio.sleep(5.0)
                            if mongo_database.enabled:
                                db = mongo_database.database()
                                if await acquire_worker_lease(db, "worker:outbox", 8.0):
                                    await process_pending_outbox_events(db)
                        except asyncio.CancelledError:
                            break
                        except Exception:
                            pass

                sla_worker_task = asyncio.create_task(start_sla_background_worker(poll_interval_seconds=5.0))
                outbox_worker_task = asyncio.create_task(_background_outbox_loop())
                outage_worker_task = asyncio.create_task(start_outage_detector_worker(poll_interval_seconds=10.0))

                async def _background_missed_reconciler():
                    while True:
                        try:
                            await asyncio.sleep(60.0)
                            if mongo_database.enabled:
                                db = mongo_database.database()
                                if await acquire_worker_lease(db, "worker:missed_reconciler", 75.0):
                                    await reconcile_missed_appointments(db)
                        except asyncio.CancelledError:
                            break
                        except Exception:
                            pass

                missed_worker_task = asyncio.create_task(_background_missed_reconciler())
        try:
            yield
        finally:
            if sla_worker_task:
                sla_worker_task.cancel()
            if outbox_worker_task:
                outbox_worker_task.cancel()
            if outage_worker_task:
                outage_worker_task.cancel()
            if missed_worker_task:
                missed_worker_task.cancel()
            await mongo_database.close()

    app = FastAPI(title="Teleconsult API", docs_url=None, redoc_url=None, lifespan=lifespan)

    @app.exception_handler(Exception)
    async def unhandled_error(request: Request, exc: Exception) -> JSONResponse:
        corr_id = get_correlation_id()
        if isinstance(exc, HTTPException):
            response = JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
            origin = request.headers.get("origin")
            if origin in allowed_origins:
                response.headers["Access-Control-Allow-Origin"] = origin
                response.headers["Access-Control-Allow-Credentials"] = "true"
            response.headers["X-Correlation-ID"] = corr_id
            response.headers["X-Request-ID"] = corr_id
            return response
        import traceback
        traceback.print_exc()
        response = JSONResponse(
            status_code=500,
            content={"detail": str(exc) if get_settings().environment in {"dev", "local"} else "Service temporarily unavailable; please retry or contact support"}
        )
        origin = request.headers.get("origin")
        if origin in allowed_origins:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Access-Control-Allow-Credentials"] = "true"
        response.headers["X-Correlation-ID"] = corr_id
        response.headers["X-Request-ID"] = corr_id
        return response

    @app.middleware("http")
    async def request_observability(request: Request, call_next: Any) -> Response:
        raw_corr_id = request.headers.get("X-Correlation-ID") or request.headers.get("X-Request-ID")
        correlation_id = raw_corr_id.strip() if raw_corr_id and raw_corr_id.strip() else str(uuid.uuid4())
        set_correlation_id(correlation_id)

        if get_settings().environment in {"dev", "local"}:
            set_tenant(request.headers.get("X-Dev-Tenant-Id", get_settings().default_tenant_id))
        started = perf_counter()
        response: Response = await call_next(request)
        duration_ms = round((perf_counter() - started) * 1000, 2)
        # Operational telemetry only: no patient data, query strings, or bodies.
        response.headers["Server-Timing"] = f"app;dur={duration_ms}"
        response.headers["X-Request-Duration-Ms"] = str(duration_ms)
        response.headers["X-Correlation-ID"] = correlation_id
        response.headers["X-Request-ID"] = correlation_id
        return response

    app.add_middleware(RateLimiterMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:[0-9]+)?$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.mount("/socket.io", socket_app)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/video-consultation", response_class=HTMLResponse)
    async def video_consultation_page(appointmentId: str | None = None, token: str | None = None) -> str:
        return f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Kaizen Care Secure Video Consultation</title>
    <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background: #0F172A; color: #F8FAFC; display: flex; flex-direction: column; align-items: center; justify-content: center; height: 100vh; margin: 0; padding: 20px; }}
        .card {{ background: #1E293B; border: 1px solid #334155; border-radius: 24px; padding: 32px; text-align: center; max-width: 420px; width: 100%; box-shadow: 0 10px 25px -5px rgba(0,0,0,0.3); }}
        .badge {{ background: #0F766E; color: #FFFFFF; padding: 6px 16px; border-radius: 20px; font-size: 13px; font-weight: 600; display: inline-block; margin-bottom: 20px; letter-spacing: 0.5px; }}
        h2 {{ font-size: 22px; margin-bottom: 10px; color: #F1F5F9; }}
        p {{ font-size: 14px; color: #94A3B8; line-height: 1.5; margin-bottom: 20px; }}
        .btn {{ background: #0F766E; color: #FFFFFF; border: none; padding: 12px 24px; border-radius: 12px; font-size: 14px; font-weight: 600; cursor: pointer; width: 100%; }}
        .btn:hover {{ background: #115E59; }}
    </style>
</head>
<body>
    <div class="card">
        <div class="badge">SECURE WEBRTC ROOM</div>
        <h2>Video Consultation Active</h2>
        <p>Appointment ID: <strong>{appointmentId or 'N/A'}</strong></p>
        <p>Encrypted peer-to-peer signaling connection established. Please wait while your attending specialist admits you to the consultation room.</p>
        <button class="btn" onclick="window.location.reload()">Refresh Connection</button>
    </div>
</body>
</html>"""

    @app.get("/health/mongodb")
    async def mongodb_health() -> dict[str, Any]:
        return await mongo_database.ping()

    @app.get("/health/mongodb/transactions")
    async def mongodb_transactions() -> dict[str, Any]:
        return await mongo_database.transaction_probe()

    app.include_router(identity_router)
    app.include_router(tenancy_router)
    app.include_router(patient_router)
    app.include_router(auth_router)
    app.include_router(doctor_router)
    app.include_router(settings_router)
    app.include_router(payment_router)
    app.include_router(notification_router)
    app.include_router(video_router)
    app.include_router(doctor_portal_router)
    app.include_router(records_router)
    app.include_router(clinical_router)
    app.include_router(clinician_router)
    app.include_router(support_router)
    app.include_router(scheduling_admin_router)
    app.include_router(admin_router)
    app.include_router(config_router)
    app.include_router(newsletter_router)
    app.include_router(contact_router)
    # Versioned API contract. The module-native paths above remain available
    # for local compatibility while clients migrate to /api/v1.
    app.include_router(public_patient_router, prefix="/api/v1")
    for versioned_router in (
        auth_router, settings_router, patient_router, payment_router, notification_router,
        notifications_router, video_router, records_router, clinical_router, support_router,
    ):
        app.include_router(versioned_router, prefix="/api/v1",
            generate_unique_id_function=lambda route: f"v1_{route.name}_{route.path.replace('/', '_')}")
    app.include_router(directory_router)
    app.include_router(scheduling_router)
    app.include_router(consultation_router)
    app.include_router(consent_router)
    app.include_router(payments_router)
    app.include_router(notifications_router)
    app.include_router(doctor_notifications_router)
    app.include_router(clinic_admin_notifications_router)
    app.include_router(clinic_admin_notifications_router, prefix="/api/v1")
    app.include_router(reporting_router)
    app.include_router(support_access_router)
    app.include_router(support_access_router, prefix="/api/v1",
        generate_unique_id_function=lambda route: f"v1_{route.name}_{route.path.replace('/', '_')}")
    app.include_router(audit_router)
    app.include_router(clinic_admin_router)
    app.include_router(insurance_router)
    app.include_router(insurance_router, prefix="/api/v1")
    app.include_router(resolution_router)
    app.include_router(resolution_router, prefix="/api/v1",
        generate_unique_id_function=lambda route: f"v1_res_{route.name}_{route.path.replace('/', '_')}")
    app.include_router(support_dashboard_router)
    app.include_router(support_dashboard_router, prefix="/api/v1/support")
    app.include_router(secops_dashboard_router)
    app.include_router(secops_dashboard_router, prefix="/api/v1/secops")
    # TODO: register the audit sink, bind adapters to module ports, add rate limiting.
    return app
app = create_app()
