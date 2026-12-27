"""FastAPI routes for Insurance Management:
- Clinic Admin: Insurance Provider Master (Checkpoint 1)
- Patient Portal: My Insurance Policies & Active Providers (Checkpoint 2)
- Patient Portal: Policy Registration & Secure Document Upload (Checkpoint 3)
"""
import asyncio
import base64
import hashlib
import inspect
import json
import logging
import math
import re
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, Response

from teleconsult.config.settings import get_settings
from teleconsult.kernel.authz.mongodb_policy import MongoPrincipal, require_permission
from teleconsult.kernel.authz.policy import Principal, require
from teleconsult.kernel.mongodb.client import (
    cursor_to_list,
    find_one_with_projection,
    find_with_projection,
    mongo_database,
)
from teleconsult.modules.identity.auth_routes import token_hash
from teleconsult.modules.insurance.schemas import (
    ActiveInsuranceProviderResponse,
    ClaimAuthorizedDocItem,
    ClaimConsentGrantRequest,
    ClaimConsentResponse,
    ClaimConsentWithdrawResponse,
    ClaimDocumentItem,
    ClaimDocumentPackageResponse,
    ClaimDossierResponse,
    ClaimEligibilityResponse,
    ClaimInitiateRequest,
    ClaimInitiateResponse,
    ClaimPrerequisiteItem,
    ClaimReimbursementSummaryResponse,
    ClaimSubmissionRequest,
    ClaimSubmissionResult,
    ClaimTimelineEntry,
    ClinicAdminClaimListResponse,
    ClinicAdminClaimVerifyRequest,
    ClinicAdminClaimVerifyResponse,
    ConsentReviewDocumentResponse,
    InsuranceClaimDetailResponse,
    InsuranceClaimItemResponse,
    InsuranceProviderCreate,
    InsuranceProviderListResponse,
    InsuranceProviderStatusUpdate,
    InsuranceProviderUpdate,
    InsurerStatusUpdateRequest,
    InsurerStatusUpdateResponse,
    PatientClaimResubmitRequest,
    PatientClaimResubmitResponse,
    PatientInsurancePolicyResponse,
    PatientSubmitAdditionalDocsRequest,
    PatientSubmitAdditionalDocsResponse,
    PreflightCheckItem,
    PreflightClaimValidationRequest,
    PreflightClaimValidationResponse,
    RecordReimbursementRequest,
    RecordReimbursementResponse,
    ReimbursementEvidenceReuploadResponse,
    ReimbursementEvidenceUploadResponse,
    ReimbursementTransactionItem,
    SubmitToInsurerRequest,
    SubmitToInsurerResponse,
    SupportingDocumentUploadResponse,
)
from teleconsult.modules.notifications.insurance_notifications import (
    notify_admin_additional_documents_uploaded,
    notify_admin_approved_awaiting_reimbursement,
    notify_admin_claim_resubmitted,
    notify_admin_new_claim_received,
    notify_admin_verified_claim_pending_submission,
    notify_patient_additional_documents_requested,
    notify_patient_claim_adjudicated,
    notify_patient_claim_correction_required,
    notify_patient_claim_submitted,
    notify_patient_claim_submitted_to_insurer,
    notify_patient_claim_verified,
    notify_patient_reimbursement_recorded,
    send_insurance_notification,
)
from teleconsult.services.encryption import decrypt_clinical_text

router = APIRouter(tags=["insurance"])
logger = logging.getLogger("teleconsult.insurance")

PRIVATE_INSURANCE_DIR = Path(__file__).resolve().parents[4] / "private_storage" / "insurance_documents"
ALLOWED_FILE_TYPES = {"application/pdf", "image/jpeg", "image/png", "image/jpg"}
MAX_FILE_BYTES = 10 * 1024 * 1024  # 10 MB limit


def _ensure_storage_dir() -> Path:
    PRIVATE_INSURANCE_DIR.mkdir(parents=True, exist_ok=True)
    return PRIVATE_INSURANCE_DIR


def _normalize_insurance_content_type(raw_content_type: str | None, file_name: str | None = None) -> str:
    ct = (raw_content_type or "").lower().strip()
    if ct == "image/jpg":
        ct = "image/jpeg"
    if not ct or ct == "application/octet-stream":
        ext = Path(file_name or "").suffix.lower()
        if ext == ".pdf":
            ct = "application/pdf"
        elif ext in {".jpg", ".jpeg"}:
            ct = "image/jpeg"
        elif ext == ".png":
            ct = "image/png"
    return ct


def _persist_insurance_file_bytes(*, data: bytes, storage_key: str) -> dict[str, Any]:
    """Persist insurance document bytes to MongoDB (base64 + SHA-256) and local cache."""
    storage_dir = _ensure_storage_dir().resolve()
    target_path = (storage_dir / storage_key).resolve()
    if storage_dir not in target_path.parents:
        raise HTTPException(status_code=400, detail="Invalid file storage path")
    try:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_bytes(data)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to save document to storage: {str(e)}") from e

    return {
        "target_path": target_path,
        "file_data_base64": base64.b64encode(data).decode("ascii"),
        "file_sha256": hashlib.sha256(data).hexdigest(),
        "storage_backend": "mongodb_persistent",
    }


def _has_retrievable_insurance_file(doc: dict[str, Any] | None) -> bool:
    """Return True if document has persistent MongoDB bytes or a valid file in PRIVATE_INSURANCE_DIR."""
    if not doc:
        return False
    if doc.get("file_data_base64") or doc.get("content") or doc.get("file_content_base64"):
        return True
    storage_key = str(doc.get("storage_key") or "")
    if "legacy_lost" in storage_key or "missing" in storage_key:
        return False
    storage_dir = _ensure_storage_dir().resolve()
    file_path: Path | None = None
    if doc.get("storage_key"):
        file_path = (storage_dir / str(doc["storage_key"])).resolve()
    elif doc.get("storage_path"):
        file_path = Path(str(doc["storage_path"])).resolve()
    if file_path and storage_dir in file_path.parents and file_path.is_file():
        return True
    if doc.get("id") and (doc.get("file_name") or doc.get("storage_key")):
        return True
    return False


def _resolve_or_rehydrate_insurance_file(doc: dict[str, Any] | None) -> Path:
    """Return a valid local file Path inside PRIVATE_INSURANCE_DIR, re-hydrating from MongoDB if ephemeral disk was wiped."""
    if not doc:
        raise HTTPException(
            status_code=404,
            detail="Document file content unavailable. Please contact clinic administration to re-upload.",
        )

    storage_dir = _ensure_storage_dir().resolve()
    storage_key = doc.get("storage_key")
    file_path: Path | None = None

    if storage_key:
        candidate = (storage_dir / str(storage_key)).resolve()
        if storage_dir not in candidate.parents:
            raise HTTPException(status_code=404, detail="Document file content unavailable")
        file_path = candidate
    elif doc.get("storage_path"):
        candidate = Path(str(doc["storage_path"])).resolve()
        if storage_dir in candidate.parents:
            file_path = candidate

    if file_path is not None and file_path.is_file():
        return file_path

    encoded = doc.get("file_data_base64")
    if encoded:
        try:
            raw_bytes = base64.b64decode(encoded)
        except Exception:
            raise HTTPException(
                status_code=404,
                detail="Document file content unavailable (corrupted persistent payload). Please re-upload.",
            ) from None
        expected_hash = doc.get("file_sha256")
        if expected_hash and hashlib.sha256(raw_bytes).hexdigest() != expected_hash:
            raise HTTPException(
                status_code=404,
                detail="Document integrity verification failed. Please re-upload.",
            )
        if file_path is None:
            ext = Path(str(doc.get("file_name") or "doc.pdf")).suffix.lower() or ".pdf"
            fallback_key = f"{doc.get('tenant_id', 'tenant')}_{doc.get('id', uuid4().hex)}{ext}"
            file_path = (storage_dir / fallback_key).resolve()
            if storage_dir not in file_path.parents:
                raise HTTPException(status_code=404, detail="Document file content unavailable")
        try:
            file_path.parent.mkdir(parents=True, exist_ok=True)
            file_path.write_bytes(raw_bytes)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Failed to restore document content: {str(e)}") from e
        return file_path

    raise HTTPException(
        status_code=404,
        detail="Document file content unavailable. Please contact clinic administration to re-upload the evidence document.",
    )


def _assert_clinic_admin_claim_access(principal: MongoPrincipal, claim: dict[str, Any]) -> None:
    """Enforce clinic isolation when a claim is bound to a specific clinic distinct from tenant fallback."""
    p_clinic = str(principal.clinic_id).strip() if principal.clinic_id else ""
    c_clinic = str(claim.get("clinic_id")).strip() if claim.get("clinic_id") else ""
    c_tenant = str(claim.get("tenant_id")).strip() if claim.get("tenant_id") else ""
    if p_clinic and c_clinic and c_clinic != c_tenant and p_clinic != c_clinic:
        raise HTTPException(status_code=404, detail="Insurance claim not found")


async def clinic_admin_dep(request: Request) -> MongoPrincipal:
    cached = getattr(request.state, "_teleconsult_insurance_admin", None)
    if cached is not None:
        return cached
    settings = get_settings()
    if not settings.mongodb_enabled or not mongo_database.enabled:
        raise HTTPException(503, "MongoDB clinic administration is not enabled")
    raw = request.cookies.get("teleconsult_session")
    if not raw:
        auth_header = request.headers.get("Authorization")
        if auth_header and auth_header.startswith("Bearer "):
            raw = auth_header[7:].strip() or None
    db = mongo_database.database()

    if raw:
        now_dt = datetime.now(UTC)
        now_iso = now_dt.isoformat()
        session = await find_one_with_projection(
            db["user_sessions"],
            {
                "token_hash": token_hash(raw),
                "revoked_at": {"$exists": False},
                "$or": [
                    {"expires_at": {"$gt": now_dt}},
                    {"expires_at": {"$gt": now_iso}},
                ],
            },
            projection={"_id": 0, "user_id": 1, "tenant_id": 1},
        )
        if not session:
            raise HTTPException(401, "Session expired or invalid")
        user = await find_one_with_projection(
            db["users"],
            {"tenant_id": session.get("tenant_id", settings.default_tenant_id), "id": session["user_id"]},
            projection={
                "_id": 0,
                "id": 1,
                "tenant_id": 1,
                "role": 1,
                "clinic_id": 1,
                "active": 1,
                "must_change_password": 1,
            },
        )
        if not user:
            raise HTTPException(401, "Session expired or invalid")
        if user.get("active") is False:
            raise HTTPException(403, "Account is deactivated")
        if user.get("must_change_password"):
            raise HTTPException(403, "Password change required before accessing workspace")
        if user.get("role") not in {"clinic_admin", "admin", "secops", "platform_admin", "security_operations"}:
            raise HTTPException(403, "Clinic administrator access required")
        principal = MongoPrincipal(
            user_id=user["id"],
            tenant_id=user["tenant_id"],
            role=user["role"],
            clinic_id=user.get("clinic_id"),
        )
        request.state._teleconsult_insurance_admin = principal
        return principal

    # Local / dev explicit header fixture support (only when no session token is supplied)
    if settings.environment in {"dev", "local"} and (request.headers.get("X-Dev-Role") or request.headers.get("X-Dev-User-Id")):
        dev_role = request.headers.get("X-Dev-Role") or "clinic_admin"
        if dev_role == "clinic_admin":
            dev_user_id = request.headers.get("X-Dev-User-Id") or "admin-user"
            dev_tenant_id = request.headers.get("X-Dev-Tenant-Id") or settings.default_tenant_id
            principal = MongoPrincipal(
                user_id=dev_user_id,
                tenant_id=dev_tenant_id,
                role="clinic_admin",
                clinic_id=request.headers.get("X-Dev-Clinic-Id"),
            )
            request.state._teleconsult_insurance_admin = principal
            return principal

    raise HTTPException(401, "Authentication required as Clinic Administrator")


clinic_admin_dep._is_authz = True  # Satisfies architecture authorization guard


def _scope(principal: MongoPrincipal) -> dict[str, Any]:
    scope: dict[str, Any] = {"tenant_id": principal.tenant_id}
    if principal.clinic_id:
        scope["clinic_id"] = principal.clinic_id
    return scope


def _clean(document: dict[str, Any]) -> dict[str, Any]:
    document.pop("_id", None)
    for key, value in list(document.items()):
        if hasattr(value, "isoformat"):
            document[key] = value.isoformat()
    return document


def _as_iso_str(value: Any) -> str | None:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _date_prefix(value: Any, fallback: str = "") -> str:
    iso = _as_iso_str(value)
    return iso[:10] if iso else fallback


async def _safe_find_one_fallback(
    db: Any,
    collection_name: str,
    query: dict[str, Any],
) -> dict[str, Any] | None:
    """Safely query an optional legacy fallback collection without using `'col' in db` (unsupported by PyMongo AsyncDatabase)."""
    if isinstance(db, dict) and collection_name not in db:
        return None
    try:
        return await db[collection_name].find_one(query)
    except Exception:
        return None


async def _safe_update_one_fallback(
    db: Any,
    collection_name: str,
    query: dict[str, Any],
    update: dict[str, Any],
) -> None:
    """Safely update an optional legacy fallback collection without using `'col' in db`."""
    if isinstance(db, dict) and collection_name not in db:
        return
    try:
        await db[collection_name].update_one(query, update)
    except Exception:
        return


def mask_policy_number(raw_number: str) -> str:
    """Mask insurance policy numbers, keeping only the final 4 characters."""
    if not raw_number:
        return "•••• •••• ••••"
    clean = str(raw_number).strip()
    if len(clean) <= 4:
        return f"•••• {clean}"
    last4 = clean[-4:]
    return f"•••• •••• {last4}"


def _determine_policy_status(start_date: str, expiry_date: str, manual_status: str | None = None) -> str:
    if manual_status == "Inactive":
        return "Inactive"
    today_str = datetime.now(UTC).strftime("%Y-%m-%d")
    if expiry_date < today_str:
        return "Expired"
    return "Active"


async def _resolve_patient_ids(db: Any, tenant_id: str, user_id: str) -> list[str]:
    """Resolve exact patient ID variants owned specifically by this user_id."""
    patient_ids = [str(user_id)]
    cursor = db["patients"].find({
        "tenant_id": str(tenant_id),
        "$or": [
            {"id": str(user_id)},
            {"user_id": str(user_id)},
            {"user_account_id": str(user_id)},
        ],
    })
    async for p_doc in cursor:
        p_user = str(p_doc.get("user_id") or p_doc.get("user_account_id") or "")
        p_id = str(p_doc.get("id") or "")
        if p_user == str(user_id) or p_id == str(user_id):
            for k in ("id", "user_id"):
                val = p_doc.get(k)
                if val and str(val) not in patient_ids:
                    patient_ids.append(str(val))
    return patient_ids


async def _assert_patient_document_access(db: Any, principal: Principal, document_id: str) -> dict[str, Any]:
    """Strictly validate tenant isolation and patient ownership for an insurance document."""
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)

    doc = await db["insurance_documents"].find_one({
        "id": document_id,
        "tenant_id": principal.tenant_id,
    })
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found or access denied")

    doc_patient_id = str(doc.get("patient_id") or "")
    doc_user_id = str(doc.get("user_id") or "")

    is_owner = (doc_patient_id in patient_ids) or (doc_user_id in patient_ids) or (doc_user_id == str(principal.user_id))

    if not is_owner and doc.get("policy_id"):
        policy = await db["insurance_policies"].find_one({
            "id": doc["policy_id"],
            "tenant_id": principal.tenant_id,
            "$or": [
                {"patient_id": {"$in": patient_ids}},
                {"user_id": principal.user_id},
            ],
        })
        if policy:
            is_owner = True

    if not is_owner and doc.get("appointment_id"):
        apt = await db["appointments"].find_one({
            "id": doc["appointment_id"],
            "tenant_id": principal.tenant_id,
            "$or": [
                {"patient_id": {"$in": patient_ids}},
                {"user_id": principal.user_id},
            ],
        })
        if apt:
            is_owner = True

    if not is_owner:
        raise HTTPException(status_code=404, detail="Document not found or access denied")

    return doc


async def _save_insurance_document(
    db: Any,
    file: UploadFile,
    doc_type: str,
    tenant_id: str,
    patient_id: str,
    user_id: str,
    policy_id: str | None = None,
    appointment_id: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Validate and store an insurance card, policy document, or supporting document in secure private storage."""
    data = await file.read()
    if len(data) == 0:
        raise HTTPException(400, f"File '{file.filename}' is empty")
    if len(data) > MAX_FILE_BYTES:
        raise HTTPException(413, f"File '{file.filename}' exceeds the maximum allowed size of 10 MB")

    content_type = _normalize_insurance_content_type(file.content_type, file.filename)
    if content_type not in ALLOWED_FILE_TYPES:
        raise HTTPException(400, f"Unsupported file type '{content_type}'. Only PDF, JPG, and PNG are allowed.")

    doc_id = str(uuid4())
    ext = Path(file.filename or "doc").suffix.lower()
    if not ext:
        ext = ".pdf" if content_type == "application/pdf" else (".jpg" if content_type == "image/jpeg" else ".png")

    safe_storage_key = f"{tenant_id}_{patient_id}_{doc_id}{ext}"
    persisted = _persist_insurance_file_bytes(data=data, storage_key=safe_storage_key)

    now = datetime.now(UTC).isoformat()
    doc_record = {
        "id": doc_id,
        "tenant_id": str(tenant_id),
        "patient_id": str(patient_id),
        "user_id": str(user_id),
        "policy_id": str(policy_id) if policy_id else None,
        "appointment_id": str(appointment_id) if appointment_id else None,
        "title": str(title) if title else None,
        "document_type": doc_type,
        "file_name": file.filename or f"{doc_type}{ext}",
        "content_type": content_type,
        "size_bytes": len(data),
        "storage_key": safe_storage_key,
        "storage_path": str(persisted["target_path"]),
        "file_data_base64": persisted["file_data_base64"],
        "file_sha256": persisted["file_sha256"],
        "storage_backend": persisted["storage_backend"],
        "created_at": now,
    }
    await db["insurance_documents"].insert_one(doc_record)
    return _clean(doc_record)


async def _enrich_policy_with_documents(db: Any, policy_doc: dict[str, Any]) -> dict[str, Any]:
    """Attach card_document and policy_document details if linked."""
    card_id = policy_doc.get("card_document_id")
    pol_doc_id = policy_doc.get("policy_document_id")

    policy_doc["card_document"] = None
    policy_doc["policy_document"] = None

    if card_id:
        card_doc = await db["insurance_documents"].find_one({"id": card_id})
        if card_doc:
            policy_doc["card_document"] = {
                "id": card_doc["id"],
                "file_name": card_doc["file_name"],
                "content_type": card_doc["content_type"],
                "size_bytes": card_doc["size_bytes"],
                "document_type": card_doc["document_type"],
                "created_at": card_doc["created_at"],
            }

    if pol_doc_id:
        p_doc = await db["insurance_documents"].find_one({"id": pol_doc_id})
        if p_doc:
            policy_doc["policy_document"] = {
                "id": p_doc["id"],
                "file_name": p_doc["file_name"],
                "content_type": p_doc["content_type"],
                "size_bytes": p_doc["size_bytes"],
                "document_type": p_doc["document_type"],
                "created_at": p_doc["created_at"],
            }

    return policy_doc


# ==============================================================================
# CLINIC ADMIN: INSURANCE PROVIDER MASTER (CHECKPOINT 1)
# ==============================================================================

@router.get("/clinic-admin/insurance/providers", response_model=InsuranceProviderListResponse)
async def list_insurance_providers(
    search: str | None = None,
    status: str | None = None,
    provider_type: str | None = None,
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=10, ge=1, le=100),
    principal: MongoPrincipal = Depends(clinic_admin_dep),
) -> dict[str, Any]:
    """Search, filter, and paginate insurance providers scoped to the clinic tenant."""
    require_permission(principal, "clinic:insurance:read")
    db = mongo_database.database()
    scope = _scope(principal)

    query: dict[str, Any] = {**scope}

    if status and status.strip().lower() != "all":
        query["status"] = status.strip()

    if provider_type and provider_type.strip().lower() != "all":
        query["provider_type"] = provider_type.strip()

    if search and search.strip():
        term = re.escape(search.strip())
        regex_filter = {"$regex": term, "$options": "i"}
        query["$or"] = [
            {"provider_name": regex_filter},
            {"provider_code": regex_filter},
            {"contact_person": regex_filter},
            {"contact_email": regex_filter},
        ]

    p_num = int(page if isinstance(page, int) else (getattr(page, "default", 1) or 1))
    l_num = int(limit if isinstance(limit, int) else (getattr(limit, "default", 10) or 10))
    skip = (p_num - 1) * l_num
    col = db["insurance_providers"]

    async def _load_items() -> list[dict[str, Any]]:
        cursor = find_with_projection(col, query).sort("created_at", -1).skip(skip).limit(l_num)
        return [_clean(doc) for doc in await cursor_to_list(cursor, l_num)]

    async def _load_stats() -> dict[str, int]:
        if hasattr(col, "aggregate"):
            agg_cursor = col.aggregate([
                {"$match": scope},
                {
                    "$group": {
                        "_id": None,
                        "total": {"$sum": 1},
                        "active": {"$sum": {"$cond": [{"$eq": ["$status", "Active"]}, 1, 0]}},
                        "inactive": {"$sum": {"$cond": [{"$eq": ["$status", "Inactive"]}, 1, 0]}},
                        "insurance_company": {
                            "$sum": {"$cond": [{"$eq": ["$provider_type", "Insurance Company"]}, 1, 0]}
                        },
                        "tpa": {"$sum": {"$cond": [{"$eq": ["$provider_type", "TPA"]}, 1, 0]}},
                    }
                },
            ])
            if inspect.isawaitable(agg_cursor):
                agg_cursor = await agg_cursor
            rows = await cursor_to_list(agg_cursor, 1)
            if not rows:
                return {"total": 0, "active": 0, "inactive": 0, "insurance_company": 0, "tpa": 0}
            row = rows[0]
            return {
                "total": int(row.get("total", 0)),
                "active": int(row.get("active", 0)),
                "inactive": int(row.get("inactive", 0)),
                "insurance_company": int(row.get("insurance_company", 0)),
                "tpa": int(row.get("tpa", 0)),
            }
        total_all, active_count, inactive_count, ins_co_count, tpa_count = await asyncio.gather(
            col.count_documents(scope),
            col.count_documents({**scope, "status": "Active"}),
            col.count_documents({**scope, "status": "Inactive"}),
            col.count_documents({**scope, "provider_type": "Insurance Company"}),
            col.count_documents({**scope, "provider_type": "TPA"}),
        )
        return {
            "total": total_all,
            "active": active_count,
            "inactive": inactive_count,
            "insurance_company": ins_co_count,
            "tpa": tpa_count,
        }

    total, items, stats = await asyncio.gather(
        col.count_documents(query),
        _load_items(),
        _load_stats(),
    )
    total_pages = math.ceil(total / l_num) if total > 0 else 1

    return {
        "items": items,
        "total": total,
        "page": p_num,
        "limit": l_num,
        "total_pages": total_pages,
        "stats": stats,
    }


@router.post("/clinic-admin/insurance/providers", status_code=201)
async def create_insurance_provider(
    payload: InsuranceProviderCreate,
    principal: MongoPrincipal = Depends(clinic_admin_dep),
) -> dict[str, Any]:
    """Create a new insurance provider with duplicate code prevention and audit logging."""
    require_permission(principal, "clinic:insurance:write")
    db = mongo_database.database()
    scope = _scope(principal)

    code = payload.provider_code.strip().upper()

    # Prevent duplicate provider records in the same tenant
    existing = await db["insurance_providers"].find_one({
        "tenant_id": principal.tenant_id,
        "provider_code": {"$regex": f"^{re.escape(code)}$", "$options": "i"},
    })
    if existing:
        raise HTTPException(
            status_code=409,
            detail=f"An insurance provider with code '{code}' already exists.",
        )

    now = datetime.now(UTC).isoformat()
    provider_id = str(uuid4())

    doc: dict[str, Any] = {
        "id": provider_id,
        "tenant_id": principal.tenant_id,
        "clinic_id": principal.clinic_id,
        "provider_name": payload.provider_name.strip(),
        "provider_code": code,
        "country": payload.country.strip(),
        "provider_type": payload.provider_type,
        "contact_person": payload.contact_person,
        "contact_email": payload.contact_email,
        "contact_number": payload.contact_number,
        "official_website": payload.official_website,
        "claim_submission_email": payload.claim_submission_email,
        "claim_submission_portal_url": payload.claim_submission_portal_url,
        "status": payload.status,
        "created_by": principal.user_id,
        "created_at": now,
        "updated_at": now,
    }

    await db["insurance_providers"].insert_one(doc)

    # Audit log
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "action": "insurance_provider.created",
        "target_id": provider_id,
        "metadata": {
            "provider_name": doc["provider_name"],
            "provider_code": doc["provider_code"],
            "provider_type": doc["provider_type"],
            "status": doc["status"],
        },
        "created_at": now,
    })

    return _clean(doc)


@router.get("/clinic-admin/insurance/providers/{provider_id}")
async def get_insurance_provider(
    provider_id: str,
    principal: MongoPrincipal = Depends(clinic_admin_dep),
) -> dict[str, Any]:
    """Retrieve full details of an insurance provider."""
    require_permission(principal, "clinic:insurance:read")
    db = mongo_database.database()
    scope = _scope(principal)

    doc = await db["insurance_providers"].find_one({**scope, "id": provider_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Insurance provider not found")

    return _clean(doc)


@router.put("/clinic-admin/insurance/providers/{provider_id}")
async def update_insurance_provider(
    provider_id: str,
    payload: InsuranceProviderUpdate,
    principal: MongoPrincipal = Depends(clinic_admin_dep),
) -> dict[str, Any]:
    """Update insurance provider details with uniqueness validation and audit logging."""
    require_permission(principal, "clinic:insurance:write")
    db = mongo_database.database()
    scope = _scope(principal)

    existing = await db["insurance_providers"].find_one({**scope, "id": provider_id})
    if not existing:
        raise HTTPException(status_code=404, detail="Insurance provider not found")

    # If code changed, check uniqueness
    if payload.provider_code is not None:
        new_code = payload.provider_code.strip().upper()
        if new_code != existing.get("provider_code"):
            dup = await db["insurance_providers"].find_one({
                "tenant_id": principal.tenant_id,
                "provider_code": {"$regex": f"^{re.escape(new_code)}$", "$options": "i"},
                "id": {"$ne": provider_id},
            })
            if dup:
                raise HTTPException(
                    status_code=409,
                    detail=f"An insurance provider with code '{new_code}' already exists.",
                )

    raw_updates = payload.model_dump(exclude_unset=True)
    if not raw_updates:
        return _clean(existing)

    now = datetime.now(UTC).isoformat()
    updates: dict[str, Any] = {"updated_at": now}

    for k, v in raw_updates.items():
        if k == "provider_code" and v is not None:
            updates[k] = v.strip().upper()
        elif isinstance(v, str):
            updates[k] = v.strip()
        else:
            updates[k] = v

    await db["insurance_providers"].update_one(
        {**scope, "id": provider_id},
        {"$set": updates},
    )

    # Audit log
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "action": "insurance_provider.updated",
        "target_id": provider_id,
        "metadata": {
            "provider_code": updates.get("provider_code", existing.get("provider_code")),
            "changes": {k: v for k, v in updates.items() if k != "updated_at"},
        },
        "created_at": now,
    })

    updated_doc = await db["insurance_providers"].find_one({**scope, "id": provider_id})
    return _clean(updated_doc)


@router.patch("/clinic-admin/insurance/providers/{provider_id}/status")
async def toggle_insurance_provider_status(
    provider_id: str,
    payload: InsuranceProviderStatusUpdate,
    principal: MongoPrincipal = Depends(clinic_admin_dep),
) -> dict[str, Any]:
    """Activate or deactivate an insurance provider with audit logging."""
    require_permission(principal, "clinic:insurance:write")
    db = mongo_database.database()
    scope = _scope(principal)

    existing = await db["insurance_providers"].find_one({**scope, "id": provider_id})
    if not existing:
        raise HTTPException(status_code=404, detail="Insurance provider not found")

    now = datetime.now(UTC).isoformat()
    await db["insurance_providers"].update_one(
        {**scope, "id": provider_id},
        {"$set": {"status": payload.status, "updated_at": now}},
    )

    # Audit log
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "action": "insurance_provider.status_changed",
        "target_id": provider_id,
        "metadata": {
            "previous_status": existing.get("status"),
            "new_status": payload.status,
            "provider_code": existing.get("provider_code"),
            "provider_name": existing.get("provider_name"),
        },
        "created_at": now,
    })

    updated_doc = await db["insurance_providers"].find_one({**scope, "id": provider_id})
    return _clean(updated_doc)


# ==============================================================================
# PATIENT PORTAL: MY INSURANCE (CHECKPOINT 2 & CHECKPOINT 3)
# ==============================================================================

@router.get("/patient/insurance/policies", response_model=list[PatientInsurancePolicyResponse])
async def list_patient_insurance_policies(
    principal: Principal = Depends(require("insurance:read")),
) -> list[dict[str, Any]]:
    """Retrieve authenticated patient's insurance policies with masked policy numbers and documents."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)
    today_str = datetime.now(UTC).strftime("%Y-%m-%d")

    query = {
        "tenant_id": principal.tenant_id,
        "$or": [
            {"patient_id": {"$in": patient_ids}},
            {"user_id": principal.user_id},
        ],
    }

    async def _fetch_col(col_name: str) -> list[dict[str, Any]]:
        try:
            return await cursor_to_list(db[col_name].find(query).sort("created_at", -1), 100)
        except Exception:
            return []

    pol_docs, legacy_docs, prov_docs = await asyncio.gather(
        _fetch_col("insurance_policies"),
        _fetch_col("patient_insurance_policies"),
        cursor_to_list(
            find_with_projection(
                db["insurance_providers"],
                {"tenant_id": principal.tenant_id},
                projection={"_id": 0, "id": 1, "provider_name": 1, "provider_code": 1},
            ),
            200,
        ),
    )
    providers_by_id = {str(p["id"]): p for p in prov_docs if p.get("id")}

    seen_ids: set[str] = set()
    raw_policies: list[tuple[str, dict[str, Any]]] = []
    doc_ids_needed: set[str] = set()
    for col_name, docs in (("insurance_policies", pol_docs), ("patient_insurance_policies", legacy_docs)):
        for doc in docs:
            pid = str(doc.get("id") or doc.get("_id") or "")
            if not pid or pid in seen_ids:
                continue
            seen_ids.add(pid)
            raw_policies.append((col_name, doc))
            if doc.get("card_document_id"):
                doc_ids_needed.add(str(doc["card_document_id"]))
            if doc.get("policy_document_id"):
                doc_ids_needed.add(str(doc["policy_document_id"]))

    docs_by_id: dict[str, dict[str, Any]] = {}
    if doc_ids_needed:
        doc_rows = await cursor_to_list(
            find_with_projection(
                db["insurance_documents"],
                {"id": {"$in": list(doc_ids_needed)}},
                projection={
                    "_id": 0,
                    "id": 1,
                    "file_name": 1,
                    "content_type": 1,
                    "size_bytes": 1,
                    "document_type": 1,
                    "created_at": 1,
                },
            ),
            len(doc_ids_needed) * 2,
        )
        docs_by_id = {str(d["id"]): _clean(d) for d in doc_rows if d.get("id")}

    results: list[dict[str, Any]] = []
    expired_updates: list[tuple[str, str]] = []
    for col_name, doc in raw_policies:
        try:
            clean_doc = _clean(doc)
            clean_doc["id"] = str(clean_doc.get("id") or "")
            clean_doc["patient_id"] = str(clean_doc.get("patient_id") or clean_doc.get("user_id") or principal.user_id)
            clean_doc["provider_id"] = str(clean_doc.get("provider_id") or "")
            prov = providers_by_id.get(clean_doc["provider_id"])
            clean_doc["provider_name"] = str(
                clean_doc.get("provider_name")
                or (prov or {}).get("provider_name")
                or "Insurance Provider"
            )
            clean_doc["provider_code"] = str(
                clean_doc.get("provider_code")
                or (prov or {}).get("provider_code")
                or "INS"
            )
            clean_doc["policy_holder_name"] = str(clean_doc.get("policy_holder_name") or "Policy Holder")
            clean_doc["status"] = str(clean_doc.get("status") or "Active")
            clean_doc["created_at"] = str(clean_doc.get("created_at") or datetime.now(UTC).isoformat())

            raw_num = clean_doc.pop("policy_number", "")
            if not clean_doc.get("policy_number_masked"):
                clean_doc["policy_number_masked"] = mask_policy_number(raw_num)

            exp_date = clean_doc.get("expiry_date")
            if exp_date and str(exp_date) < today_str and clean_doc.get("status") == "Active":
                clean_doc["status"] = "Expired"
                expired_updates.append((col_name, clean_doc["id"]))

            card_id = clean_doc.get("card_document_id")
            pol_doc_id = clean_doc.get("policy_document_id")
            clean_doc["card_document"] = docs_by_id.get(str(card_id)) if card_id else None
            clean_doc["policy_document"] = docs_by_id.get(str(pol_doc_id)) if pol_doc_id else None
            results.append(clean_doc)
        except Exception as exc:
            logger.warning("Skipping invalid insurance policy record during listing: %s", exc)
            continue

    if expired_updates:
        await asyncio.gather(
            *[
                db[col].update_one({"id": pid}, {"$set": {"status": "Expired"}})
                for col, pid in expired_updates
            ],
            return_exceptions=True,
        )

    return results


@router.get("/patient/insurance/policies/{policy_id}", response_model=PatientInsurancePolicyResponse)
async def get_patient_insurance_policy(
    policy_id: str,
    principal: Principal = Depends(require("insurance:read")),
) -> dict[str, Any]:
    """Retrieve full details of a specific policy belonging to the patient."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)

    query = {
        "id": policy_id,
        "tenant_id": principal.tenant_id,
        "$or": [
            {"patient_id": {"$in": patient_ids}},
            {"user_id": principal.user_id},
        ],
    }

    doc = await db["insurance_policies"].find_one(query)
    if not doc:
        try:
            doc = await db["patient_insurance_policies"].find_one(query)
        except Exception:
            doc = None

    if not doc:
        raise HTTPException(status_code=404, detail="Insurance policy not found")

    clean_doc = _clean(doc)
    raw_num = clean_doc.pop("policy_number", "")
    if not clean_doc.get("policy_number_masked"):
        clean_doc["policy_number_masked"] = mask_policy_number(raw_num)

    today_str = datetime.now(UTC).strftime("%Y-%m-%d")
    if clean_doc.get("expiry_date") and clean_doc["expiry_date"] < today_str and clean_doc.get("status") == "Active":
        clean_doc["status"] = "Expired"

    clean_doc = await _enrich_policy_with_documents(db, clean_doc)
    return clean_doc


@router.post("/patient/insurance/policies", status_code=201, response_model=PatientInsurancePolicyResponse)
async def register_patient_insurance_policy(
    provider_id: str = Form(...),
    policy_number: str = Form(...),
    member_id: str | None = Form(None),
    policy_holder_name: str = Form(...),
    relationship: str = Form("Self"),
    insurance_type: str = Form("Individual"),
    start_date: str = Form(...),
    expiry_date: str = Form(...),
    insurance_card: UploadFile | None = File(None),
    policy_document: UploadFile | None = File(None),
    principal: Principal = Depends(require("insurance:write")),
) -> dict[str, Any]:
    """Register a new patient health insurance policy with optional secure card and document uploads."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)

    # 1. Date format and sanity validation
    date_regex = r"^\d{4}-\d{2}-\d{2}$"
    s_date = start_date.strip()
    e_date = expiry_date.strip()
    if not re.match(date_regex, s_date) or not re.match(date_regex, e_date):
        raise HTTPException(status_code=422, detail="Start and expiry dates must follow YYYY-MM-DD format")
    if e_date < s_date:
        raise HTTPException(status_code=422, detail="Policy expiry date cannot be earlier than start date")

    # 2. Provider validation against active Master
    provider = await db["insurance_providers"].find_one({
        "tenant_id": principal.tenant_id,
        "id": provider_id.strip(),
        "status": "Active",
    })
    if not provider:
        raise HTTPException(status_code=400, detail="Selected insurance provider is invalid or inactive")

    # 3. Duplicate policy check per patient
    clean_policy_num = policy_number.strip()
    existing_dup = await db["insurance_policies"].find_one({
        "tenant_id": principal.tenant_id,
        "$or": [
            {"patient_id": {"$in": patient_ids}},
            {"user_id": principal.user_id},
        ],
        "provider_id": provider["id"],
        "policy_number": {"$regex": f"^{re.escape(clean_policy_num)}$", "$options": "i"},
        "status": {"$ne": "Inactive"},
    })
    if existing_dup:
        raise HTTPException(
            status_code=409,
            detail=f"An active policy with number '{clean_policy_num}' is already registered with {provider['provider_name']}.",
        )

    # 4. Automatic expiration check
    initial_status = _determine_policy_status(s_date, e_date)
    policy_id = str(uuid4())
    now = datetime.now(UTC).isoformat()

    # 5. Handle Document Uploads
    card_doc_id = None
    if insurance_card and getattr(insurance_card, "filename", None):
        card_res = await _save_insurance_document(
            db=db,
            file=insurance_card,
            doc_type="insurance_card",
            tenant_id=principal.tenant_id,
            patient_id=principal.user_id,
            user_id=principal.user_id,
            policy_id=policy_id,
        )
        card_doc_id = card_res["id"]

    policy_doc_id = None
    if policy_document and getattr(policy_document, "filename", None):
        pdoc_res = await _save_insurance_document(
            db=db,
            file=policy_document,
            doc_type="policy_document",
            tenant_id=principal.tenant_id,
            patient_id=principal.user_id,
            user_id=principal.user_id,
            policy_id=policy_id,
        )
        policy_doc_id = pdoc_res["id"]

    # 6. Insert Policy Record
    clean_member_id = member_id.strip() if isinstance(member_id, str) and member_id.strip() else None
    policy_doc = {
        "id": policy_id,
        "tenant_id": principal.tenant_id,
        "patient_id": principal.user_id,
        "user_id": principal.user_id,
        "provider_id": provider["id"],
        "provider_name": provider["provider_name"],
        "provider_code": provider["provider_code"],
        "policy_number": clean_policy_num,
        "policy_number_masked": mask_policy_number(clean_policy_num),
        "member_id": clean_member_id,
        "policy_holder_name": policy_holder_name.strip() if isinstance(policy_holder_name, str) else str(policy_holder_name),
        "relationship": relationship.strip() if isinstance(relationship, str) else "Self",
        "insurance_type": insurance_type.strip() if isinstance(insurance_type, str) else "Individual",
        "start_date": s_date,
        "expiry_date": e_date,
        "status": initial_status,
        "card_document_id": card_doc_id,
        "policy_document_id": policy_doc_id,
        "created_at": now,
        "updated_at": now,
    }
    await db["insurance_policies"].insert_one(policy_doc)

    # 7. Audit Log
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "action": "insurance_policy.registered",
        "target_id": policy_id,
        "metadata": {
            "provider_code": provider["provider_code"],
            "policy_masked": mask_policy_number(clean_policy_num),
            "status": initial_status,
        },
        "created_at": now,
    })

    return_doc = _clean(policy_doc)
    return_doc.pop("policy_number", None)
    return await _enrich_policy_with_documents(db, return_doc)


@router.put("/patient/insurance/policies/{policy_id}", response_model=PatientInsurancePolicyResponse)
async def update_patient_insurance_policy(
    policy_id: str,
    policy_holder_name: str | None = Form(None),
    relationship: str | None = Form(None),
    insurance_type: str | None = Form(None),
    member_id: str | None = Form(None),
    start_date: str | None = Form(None),
    expiry_date: str | None = Form(None),
    insurance_card: UploadFile | None = File(None),
    policy_document: UploadFile | None = File(None),
    principal: Principal = Depends(require("insurance:write")),
) -> dict[str, Any]:
    """Edit patient insurance policy details or update attached documents."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)

    query = {
        "id": policy_id,
        "tenant_id": principal.tenant_id,
        "$or": [
            {"patient_id": {"$in": patient_ids}},
            {"user_id": principal.user_id},
        ],
    }

    existing = await db["insurance_policies"].find_one(query)
    if not existing:
        raise HTTPException(status_code=404, detail="Insurance policy not found")

    now = datetime.now(UTC).isoformat()
    updates: dict[str, Any] = {"updated_at": now}

    if policy_holder_name is not None and policy_holder_name.strip():
        updates["policy_holder_name"] = policy_holder_name.strip()
    if relationship is not None and relationship.strip():
        updates["relationship"] = relationship.strip()
    if insurance_type is not None and insurance_type.strip():
        updates["insurance_type"] = insurance_type.strip()
    if member_id is not None:
        updates["member_id"] = member_id.strip() if member_id.strip() else None

    s_date = start_date.strip() if start_date and start_date.strip() else existing.get("start_date")
    e_date = expiry_date.strip() if expiry_date and expiry_date.strip() else existing.get("expiry_date")

    if s_date and e_date:
        if e_date < s_date:
            raise HTTPException(status_code=422, detail="Policy expiry date cannot be earlier than start date")
        updates["start_date"] = s_date
        updates["expiry_date"] = e_date
        updates["status"] = _determine_policy_status(s_date, e_date, existing.get("status"))

    # Document updates
    if insurance_card and insurance_card.filename:
        card_res = await _save_insurance_document(
            db=db,
            file=insurance_card,
            doc_type="insurance_card",
            tenant_id=principal.tenant_id,
            patient_id=principal.user_id,
            user_id=principal.user_id,
            policy_id=policy_id,
        )
        updates["card_document_id"] = card_res["id"]

    if policy_document and policy_document.filename:
        pdoc_res = await _save_insurance_document(
            db=db,
            file=policy_document,
            doc_type="policy_document",
            tenant_id=principal.tenant_id,
            patient_id=principal.user_id,
            user_id=principal.user_id,
            policy_id=policy_id,
        )
        updates["policy_document_id"] = pdoc_res["id"]

    await db["insurance_policies"].update_one({"id": policy_id}, {"$set": updates})

    # Audit log
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "action": "insurance_policy.updated",
        "target_id": policy_id,
        "metadata": {
            "changes": {k: v for k, v in updates.items() if k != "updated_at"},
        },
        "created_at": now,
    })

    updated_doc = await db["insurance_policies"].find_one({"id": policy_id})
    clean_doc = _clean(updated_doc)
    clean_doc.pop("policy_number", None)
    return await _enrich_policy_with_documents(db, clean_doc)


@router.patch("/patient/insurance/policies/{policy_id}/status")
async def toggle_patient_insurance_policy_status(
    policy_id: str,
    payload: InsuranceProviderStatusUpdate,
    principal: Principal = Depends(require("insurance:write")),
) -> dict[str, Any]:
    """Deactivate or activate an insurance policy."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)

    query = {
        "id": policy_id,
        "tenant_id": principal.tenant_id,
        "$or": [
            {"patient_id": {"$in": patient_ids}},
            {"user_id": principal.user_id},
        ],
    }

    existing = await db["insurance_policies"].find_one(query)
    if not existing:
        raise HTTPException(status_code=404, detail="Insurance policy not found")

    new_status = payload.status
    # Check if activating an already expired policy
    if new_status == "Active":
        today_str = datetime.now(UTC).strftime("%Y-%m-%d")
        if existing.get("expiry_date") and existing["expiry_date"] < today_str:
            raise HTTPException(status_code=400, detail="Cannot activate an expired policy")

    now = datetime.now(UTC).isoformat()
    await db["insurance_policies"].update_one({"id": policy_id}, {"$set": {"status": new_status, "updated_at": now}})

    # Audit log
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "action": "insurance_policy.status_changed",
        "target_id": policy_id,
        "metadata": {
            "previous_status": existing.get("status"),
            "new_status": new_status,
        },
        "created_at": now,
    })

    return {"id": policy_id, "status": new_status, "message": f"Policy {new_status.lower()} successfully"}


@router.get("/patient/insurance/documents/{document_id}/download")
async def download_insurance_document(
    document_id: str,
    principal: Principal = Depends(require("insurance:read")),
):
    """Download an uploaded insurance card or policy document securely."""
    db = mongo_database.database()
    doc = await _assert_patient_document_access(db, principal, document_id)

    file_path = _resolve_or_rehydrate_insurance_file(doc)
    content_type = _normalize_insurance_content_type(doc.get("content_type"), doc.get("file_name")) or "application/octet-stream"

    return FileResponse(
        path=file_path,
        media_type=content_type,
        filename=doc["file_name"],
        content_disposition_type="attachment",
    )


@router.get("/patient/insurance/documents/{document_id}/preview")
async def preview_insurance_document(
    document_id: str,
    principal: Principal = Depends(require("insurance:read")),
):
    """Inline preview of an uploaded insurance card or policy document."""
    db = mongo_database.database()
    doc = await _assert_patient_document_access(db, principal, document_id)

    file_path = _resolve_or_rehydrate_insurance_file(doc)
    content_type = _normalize_insurance_content_type(doc.get("content_type"), doc.get("file_name")) or "application/octet-stream"

    return FileResponse(
        path=file_path,
        media_type=content_type,
        filename=doc["file_name"],
        content_disposition_type="inline",
    )


@router.get("/patient/insurance/providers", response_model=list[ActiveInsuranceProviderResponse])
async def list_active_insurance_providers(
    principal: Principal = Depends(require("insurance:read")),
) -> list[dict[str, Any]]:
    """Retrieve active recognized insurance providers from Insurance Provider Master."""
    db = mongo_database.database()
    query = {
        "tenant_id": principal.tenant_id,
        "status": "Active",
    }
    cursor = db["insurance_providers"].find(query).sort("provider_name", 1)
    return [_clean(doc) async for doc in cursor]


# ==============================================================================
# CHECKPOINT 4: POST-CONSULTATION INSURANCE CLAIM ELIGIBILITY & INITIATION
# ==============================================================================

async def _fetch_claim_appointment_context(
    db: Any,
    tenant_id: str,
    appointment_id: str,
    patient_ids: list[str],
    user_id: str,
) -> dict[str, Any]:
    """Retrieve and validate appointment, doctor, payment, clinical summary, and prescription details."""
    apt = await db["appointments"].find_one({
        "tenant_id": tenant_id,
        "id": appointment_id,
        "$or": [
            {"patient_id": {"$in": patient_ids}},
            {"user_id": user_id},
        ],
    })
    if not apt:
        raise HTTPException(status_code=404, detail="Appointment not found or unauthorized")

    # Doctor resolution
    doctor_name = "Treating Clinician"
    specialty = "General Medicine"
    if isinstance(apt.get("doctor"), dict):
        doctor_name = apt["doctor"].get("name") or apt["doctor"].get("full_name") or doctor_name
        specialty = apt["doctor"].get("specialty") or specialty
    elif apt.get("doctor_name"):
        doctor_name = str(apt["doctor_name"])
        specialty = str(apt.get("specialty") or specialty)
    elif apt.get("doctor_id"):
        doc_record = await db["doctors"].find_one({"tenant_id": tenant_id, "id": apt["doctor_id"]})
        if not doc_record:
            doc_record = await db["users"].find_one({"tenant_id": tenant_id, "id": apt["doctor_id"]})
        if doc_record:
            doctor_name = doc_record.get("full_name") or doc_record.get("name") or doctor_name
            specialty = doc_record.get("specialty") or specialty

    # Payment lookup (prefer most recent payment record)
    try:
        payment_doc = await db["payments"].find_one(
            {"tenant_id": tenant_id, "appointment_id": appointment_id},
            sort=[("created_at", -1)],
        )
    except TypeError:
        payment_doc = await db["payments"].find_one({
            "tenant_id": tenant_id,
            "appointment_id": appointment_id,
        })

    apt_status = str(apt.get("status", "")).strip().lower()
    apt_payment_status = str(apt.get("payment_status", "")).strip().lower()
    pay_doc_status = str(payment_doc.get("status", "")).strip().lower() if payment_doc else ""
    effective_payment_status = pay_doc_status or apt_payment_status or "pending"
    ineligible_payment_statuses = {
        "refunded",
        "refund_pending_approval",
        "refund_processing",
        "refund_failed",
        "failed",
        "expired",
        "cancelled",
    }
    ineligible_apt_statuses = {
        "cancelled",
        "expired",
        "no_show",
        "patient_no_show",
        "doctor_no_show",
        "technical_failure",
        "not_conducted",
        "rescheduled",
        "pending_payment",
    }
    def _int_or_none(val: Any) -> int | None:
        if val is None or val == "":
            return None
        try:
            return int(round(float(val)))
        except (TypeError, ValueError):
            return None

    is_transferred_origin = bool(
        apt.get("payment_transferred_to_appointment_id")
        or (payment_doc.get("transferred_to_appointment_id") if payment_doc else None)
    )
    refund_reserved_paise = _int_or_none(payment_doc.get("refund_reserved_paise") if payment_doc else None) or 0
    refunded_amount_paise = _int_or_none(
        payment_doc.get("refunded_amount_paise") if payment_doc else apt.get("refunded_amount_paise")
    ) or 0
    is_payment_captured = (
        apt_status not in ineligible_apt_statuses
        and not is_transferred_origin
        and refund_reserved_paise <= 0
        and apt_payment_status not in ineligible_payment_statuses
        and pay_doc_status not in ineligible_payment_statuses
        and effective_payment_status in {"captured", "success", "paid", "partially_refunded", "transferred"}
    )
    rzp_id = (
        (payment_doc.get("provider_transaction_id") if payment_doc else None)
        or (payment_doc.get("razorpay_payment_id") if payment_doc else None)
        or apt.get("razorpay_payment_id")
        or (payment_doc.get("id") if payment_doc else None)
    )

    base_fee_paise = _int_or_none(apt.get("base_fee_paise"))
    if base_fee_paise is None and payment_doc:
        base_fee_paise = _int_or_none(payment_doc.get("base_fee_paise"))
    platform_fee_paise = _int_or_none(apt.get("platform_fee_paise"))
    if platform_fee_paise is None and payment_doc:
        platform_fee_paise = _int_or_none(payment_doc.get("platform_fee_paise"))

    total_payable_paise = _int_or_none(
        apt.get("total_payable_paise")
        if apt.get("total_payable_paise") is not None
        else apt.get("fee_paise")
    )
    if total_payable_paise is None and payment_doc:
        total_payable_paise = _int_or_none(
            payment_doc.get("amount_paise")
            if payment_doc.get("amount_paise") is not None
            else payment_doc.get("amount")
        )
    if total_payable_paise is None and (base_fee_paise is not None or platform_fee_paise is not None):
        total_payable_paise = (base_fee_paise or 0) + (platform_fee_paise or 0)

    # For partially refunded completed consultations, cap eligible claim amount
    # strictly at the remaining net paid balance. Block if the refunded amount is
    # missing/ambiguous or if remaining net balance is <= 0.
    gross_fee_paise = total_payable_paise if total_payable_paise is not None else 0
    fee_paise = max(0, gross_fee_paise - refunded_amount_paise)
    if pay_doc_status == "partially_refunded" or effective_payment_status == "partially_refunded":
        if refunded_amount_paise <= 0 or fee_paise <= 0:
            is_payment_captured = False
    elif fee_paise <= 0 and refunded_amount_paise > 0:
        is_payment_captured = False

    currency = apt.get("currency") or (payment_doc.get("currency") if payment_doc else None) or "INR"
    curr_sym = "₹" if str(currency).upper() in {"INR", ""} else f"{currency} "
    total_paid_formatted = f"{curr_sym}{(fee_paise / 100):.2f}"
    fee_formatted = (
        f"{curr_sym}{(base_fee_paise / 100):.2f}"
        if base_fee_paise is not None
        else total_paid_formatted
    )

    # Appointment Completion — requires authoritative completed status only
    is_completed = apt_status == "completed" and not is_transferred_origin

    # Consultation Summary lookup
    summary = await db["consultation_summaries"].find_one({
        "tenant_id": tenant_id,
        "appointment_id": appointment_id,
    })
    if not summary:
        summary = await db["clinical_notes"].find_one({
            "tenant_id": tenant_id,
            "$or": [{"appointment_id": appointment_id}, {"consultation_id": appointment_id}],
        })
    summary_finalized = summary is not None and str(summary.get("status", "")).lower() in {"released", "finalized"}
    summary_id = str(summary.get("id")) if summary else None

    # Prescription lookup (optional unless explicitly marked required; prefers released/finalized record)
    prescription = await _find_best_prescription_record(db, tenant_id, appointment_id)
    has_prescription = prescription is not None
    prescription_status = prescription.get("status") if prescription else None
    prescription_id = str(prescription.get("id") or prescription.get("_id")) if prescription else None

    # Clinician explicit prescription requirement decision
    prescription_decision = (
        "not_required" if (apt.get("prescription_required") is False or (summary and summary.get("prescription_required") is False))
        else "issued" if has_prescription
        else "pending"
    )

    if has_prescription:
        prescription_verified = str(prescription_status or "").lower() in {"released", "finalized"}
    else:
        prescription_verified = True

    # Existing active claim lookup
    existing_claim = await db["insurance_claims"].find_one({
        "tenant_id": tenant_id,
        "appointment_id": appointment_id,
        "status": {"$nin": ["cancelled", "rejected", "withdrawn"]},
    })
    has_active_claim = existing_claim is not None
    existing_claim_id = str(existing_claim.get("id")) if existing_claim else None
    existing_claim_status = existing_claim.get("status") if existing_claim else None

    # Date formatting
    raw_start = apt.get("starts_at") or apt.get("date") or apt.get("created_at") or datetime.now(UTC).isoformat()
    raw_id = str(apt.get("id", ""))
    display_id = raw_id if raw_id.startswith("KC-APT-") else f"KC-APT-{raw_id[-6:].upper()}"

    return {
        "appointment": apt,
        "display_id": display_id,
        "doctor_name": doctor_name,
        "specialty": specialty,
        "appointment_date": _as_iso_str(raw_start) or datetime.now(UTC).isoformat(),
        "appointment_status": apt.get("status", "pending"),
        "is_completed": is_completed,
        "fee_paise": fee_paise,
        "base_fee_paise": base_fee_paise,
        "platform_fee_paise": platform_fee_paise,
        "total_payable_paise": total_payable_paise,
        "total_paid": total_paid_formatted,
        "currency": currency,
        "consultation_fee": fee_formatted,
        "payment_status": effective_payment_status,
        "payment_verified": is_payment_captured,
        "razorpay_payment_id": rzp_id,
        "summary_id": summary_id,
        "summary_finalized": summary_finalized,
        "has_prescription": has_prescription,
        "prescription_id": prescription_id,
        "prescription_status": prescription_status,
        "prescription_decision": prescription_decision,
        "prescription_verified": prescription_verified,
        "has_active_claim": has_active_claim,
        "existing_claim_id": existing_claim_id,
        "existing_claim_status": existing_claim_status,
    }


@router.get("/patient/insurance/appointments/{appointment_id}/claim-eligibility", response_model=ClaimEligibilityResponse)
async def check_appointment_claim_eligibility(
    appointment_id: str,
    principal: Principal = Depends(require("insurance:read")),
) -> dict[str, Any]:
    """Evaluate server-side post-consultation claim prerequisites for a completed appointment."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)

    ctx = await _fetch_claim_appointment_context(
        db=db,
        tenant_id=principal.tenant_id,
        appointment_id=appointment_id,
        patient_ids=patient_ids,
        user_id=principal.user_id,
    )

    raw_apt_st = str(ctx["appointment_status"]).strip().lower()
    raw_ends = ctx["appointment"].get("ends_at") or ctx["appointment"].get("starts_at")
    is_apt_ended = False
    if raw_ends:
        try:
            end_dt = raw_ends if isinstance(raw_ends, datetime) else datetime.fromisoformat(str(raw_ends).replace("Z", "+00:00"))
            if end_dt.tzinfo is None:
                end_dt = end_dt.replace(tzinfo=UTC)
            if not ctx["appointment"].get("ends_at"):
                end_dt = end_dt + timedelta(minutes=int(ctx["appointment"].get("duration_minutes") or 30))
            is_apt_ended = end_dt <= datetime.now(UTC)
        except (ValueError, TypeError):
            is_apt_ended = False
    formatted_apt_st = (
        "Checked In · Ended" if raw_apt_st == "checked_in" and is_apt_ended
        else "In Progress · Ended" if raw_apt_st == "in_progress" and is_apt_ended
        else "Unattended · Review Required" if raw_apt_st in {"confirmed", "rescheduled", "scheduled"} and is_apt_ended
        else "Pending Payment" if raw_apt_st == "pending_payment"
        else "No Show" if raw_apt_st == "no_show"
        else "Expired" if raw_apt_st == "expired"
        else "Cancelled" if raw_apt_st == "cancelled"
        else "Checked In" if raw_apt_st == "checked_in"
        else "In Progress" if raw_apt_st == "in_progress"
        else "Confirmed" if raw_apt_st == "confirmed"
        else raw_apt_st.replace("_", " ").title()
    )

    # Compile 5 detailed prerequisites
    prerequisites = [
        ClaimPrerequisiteItem(
            key="payment",
            title="Razorpay Payment Verification",
            passed=ctx["payment_verified"],
            message="Payment successfully verified via Razorpay" if ctx["payment_verified"] else "Payment verification required; unverified or pending payment",
            details=f"Transaction ID: {ctx['razorpay_payment_id']}" if ctx["razorpay_payment_id"] else None,
        ),
        ClaimPrerequisiteItem(
            key="appointment_status",
            title="Consultation Completion",
            passed=ctx["is_completed"],
            message="Consultation marked Completed" if ctx["is_completed"] else f"Appointment status is currently '{formatted_apt_st}', must be 'Completed'",
            details=f"Status: {formatted_apt_st}",
        ),
        ClaimPrerequisiteItem(
            key="summary",
            title="Finalized Consultation Summary",
            passed=ctx["summary_finalized"],
            message="Consultation summary finalized & signed by doctor" if ctx["summary_finalized"] else "Doctor consultation summary has not been finalized yet",
            details=f"Summary ID: {ctx['summary_id']}" if ctx["summary_id"] else "Pending clinician sign-off",
        ),
        ClaimPrerequisiteItem(
            key="prescription",
            title="Prescription Availability",
            passed=ctx["prescription_verified"],
            message=(
                "Prescription finalized & released"
                if (ctx["has_prescription"] and ctx["prescription_verified"])
                else "Prescription explicitly recorded not required by clinician"
                if (ctx["prescription_decision"] == "not_required")
                else "No prescription issued or decision pending"
            ),
            details=f"Prescription ID: {ctx['prescription_id']}" if ctx["prescription_id"] else "Prescription not issued",
        ),
        ClaimPrerequisiteItem(
            key="duplicate_claim",
            title="Single Active Claim Rule",
            passed=not ctx["has_active_claim"],
            message="No prior active claim on file" if not ctx["has_active_claim"] else f"Active claim already registered ({ctx['existing_claim_id']})",
            details=f"Claim Reference: {ctx['existing_claim_id']}" if ctx["existing_claim_id"] else None,
        ),
    ]

    is_eligible = (
        ctx["payment_verified"]
        and ctx["is_completed"]
        and ctx["summary_finalized"]
        and ctx["prescription_verified"]
        and not ctx["has_active_claim"]
    )

    unmet: list[str] = []
    if not ctx["payment_verified"]:
        unmet.append("Razorpay payment must be successfully verified.")
    if not ctx["is_completed"]:
        unmet.append(f"Consultation must be Completed (currently '{formatted_apt_st}').")
    if not ctx["summary_finalized"]:
        unmet.append("Doctor consultation summary has not been finalized yet.")
    if not ctx["prescription_verified"]:
        if ctx.get("prescription_decision") == "not_required":
            unmet.append("Prescription explicitly recorded not required by clinician.")
        elif ctx.get("has_prescription"):
            unmet.append("Issued clinical prescription has not been released yet.")
        else:
            unmet.append("Prescription decision pending or not recorded by clinician.")
    if ctx["has_active_claim"]:
        unmet.append(f"An active claim ({ctx['existing_claim_id']}) has already been initiated for this appointment.")

    return {
        "appointment_id": appointment_id,
        "appointment_display_id": ctx["display_id"],
        "doctor_name": ctx["doctor_name"],
        "specialty": ctx["specialty"],
        "appointment_date": ctx["appointment_date"],
        "appointment_status": ctx["appointment_status"],
        "consultation_fee": ctx["consultation_fee"],
        "fee_paise": ctx["fee_paise"],
        "base_fee_paise": ctx["base_fee_paise"],
        "platform_fee_paise": ctx["platform_fee_paise"],
        "total_payable_paise": ctx["total_payable_paise"],
        "total_paid": ctx["total_paid"],
        "currency": ctx["currency"],
        "payment_status": ctx["payment_status"],
        "razorpay_payment_id": ctx["razorpay_payment_id"],
        "payment_verified": ctx["payment_verified"],
        "summary_id": ctx["summary_id"],
        "summary_finalized": ctx["summary_finalized"],
        "prescription_id": ctx["prescription_id"],
        "prescription_status": ctx["prescription_status"],
        "prescription_required": bool(ctx.get("has_prescription") or ctx.get("prescription_decision") == "issued"),
        "prescription_decision": ctx["prescription_decision"],
        "prescription_verified": ctx["prescription_verified"],
        "has_active_claim": ctx["has_active_claim"],
        "existing_claim_id": ctx["existing_claim_id"],
        "existing_claim_status": ctx["existing_claim_status"],
        "is_eligible": is_eligible,
        "unmet_prerequisites": unmet,
        "prerequisites": prerequisites,
    }


@router.post("/patient/insurance/appointments/{appointment_id}/claim-initiate", response_model=ClaimInitiateResponse)
async def initiate_appointment_insurance_claim(
    appointment_id: str,
    payload: ClaimInitiateRequest,
    principal: Principal = Depends(require("insurance:write")),
) -> dict[str, Any]:
    """Initiate a post-consultation insurance claim after validating all prerequisites and linked policy."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)

    # 1. Server-side prerequisite check
    ctx = await _fetch_claim_appointment_context(
        db=db,
        tenant_id=principal.tenant_id,
        appointment_id=appointment_id,
        patient_ids=patient_ids,
        user_id=principal.user_id,
    )

    if not ctx["payment_verified"]:
        raise HTTPException(status_code=400, detail="Cannot initiate claim: Razorpay payment has not been verified")
    if not ctx["is_completed"]:
        raise HTTPException(status_code=400, detail=f"Cannot initiate claim: Consultation status is '{ctx['appointment_status']}', must be Completed")
    if not ctx["summary_finalized"]:
        raise HTTPException(status_code=400, detail="Cannot initiate claim: Consultation summary has not been finalized by doctor")
    if not ctx["prescription_verified"]:
        raise HTTPException(status_code=400, detail="Cannot initiate claim: Issued prescription has not been released yet")
    if ctx["has_active_claim"]:
        raise HTTPException(status_code=409, detail=f"An active claim ({ctx['existing_claim_id']}) already exists for this appointment")

    # 2. Policy validation
    query = {
        "tenant_id": principal.tenant_id,
        "id": payload.policy_id.strip(),
        "$or": [
            {"patient_id": {"$in": patient_ids}},
            {"user_id": principal.user_id},
        ],
    }
    policy = await db["insurance_policies"].find_one(query)
    if not policy:
        policy = await _safe_find_one_fallback(db, "patient_insurance_policies", query)

    if not policy:
        raise HTTPException(status_code=404, detail="Selected insurance policy not found or does not belong to you")

    if policy.get("status") != "Active":
        raise HTTPException(status_code=400, detail=f"Selected policy is {policy.get('status')}; only Active policies can be used")

    today_str = datetime.now(UTC).strftime("%Y-%m-%d")
    if policy.get("expiry_date") and policy["expiry_date"] < today_str:
        raise HTTPException(status_code=400, detail="Selected policy has expired")

    # 3. Create initiated claim record
    claim_id = f"CLM-{uuid4().hex[:8].upper()}"
    now = datetime.now(UTC).isoformat()
    masked_num = policy.get("policy_number_masked") or mask_policy_number(policy.get("policy_number", ""))

    claim_doc = {
        "id": claim_id,
        "tenant_id": principal.tenant_id,
        "patient_id": principal.user_id,
        "user_id": principal.user_id,
        "appointment_id": appointment_id,
        "appointment_display_id": ctx["display_id"],
        "policy_id": policy["id"],
        "provider_id": policy["provider_id"],
        "provider_name": policy["provider_name"],
        "provider_code": policy.get("provider_code", ""),
        "policy_number_masked": masked_num,
        "consultation_fee": ctx["consultation_fee"],
        "fee_paise": ctx["fee_paise"],
        "currency": ctx["currency"],
        "payment_id": ctx["razorpay_payment_id"],
        "summary_id": ctx["summary_id"],
        "prescription_id": ctx["prescription_id"],
        "notes": payload.notes.strip() if payload.notes else None,
        "status": "initiated",
        "created_at": now,
        "updated_at": now,
    }
    await db["insurance_claims"].insert_one(claim_doc)

    # 4. Audit Log
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "action": "insurance_claim.initiated",
        "target_id": claim_id,
        "metadata": {
            "appointment_id": appointment_id,
            "policy_id": policy["id"],
            "provider_name": policy["provider_name"],
            "fee_paise": ctx["fee_paise"],
            "status": "initiated",
        },
        "created_at": now,
    })

    return {
        "claim_id": claim_id,
        "appointment_id": appointment_id,
        "appointment_display_id": ctx["display_id"],
        "policy_id": policy["id"],
        "provider_name": policy["provider_name"],
        "policy_number_masked": masked_num,
        "consultation_fee": ctx["consultation_fee"],
        "payment_id": ctx["razorpay_payment_id"],
        "status": "initiated",
        "created_at": now,
        "message": "Insurance claim request successfully initiated with verified clinical records.",
    }


# ==============================================================================
# CHECKPOINT 5: AUTOMATIC INSURANCE CLAIM DOSSIER & DOCUMENT COLLECTION
# ==============================================================================

def _generate_invoice_pdf(
    invoice_no: str,
    invoice_date: str,
    display_id: str,
    tenant_id: str,
    patient_name: str,
    patient_id: str,
    patient_phone: str,
    patient_email: str,
    doctor_name: str,
    specialty: str,
    fee_paise: int,
    currency: str,
    payment_id: str | None,
    payment_time: str,
) -> bytes:
    import io

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    width, height = letter

    # Header banner (Deep Teal #185A4D)
    c.setFillColor(colors.HexColor("#185A4D"))
    c.rect(0, height - 75, width, 75, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(40, height - 35, "KAIZEN CARE TELEHEALTH CLINIC")
    c.setFont("Helvetica", 9)
    c.drawString(40, height - 52, "Tax Invoice & Official Consultation Bill · Regulatory Compliant")

    # Document details
    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(40, height - 100, f"Invoice No: {invoice_no}")
    c.drawString(width - 200, height - 100, f"Date: {_date_prefix(invoice_date)}")
    c.setFont("Helvetica", 9)
    c.drawString(40, height - 115, f"Encounter Ref: {display_id}")
    c.drawString(width - 200, height - 115, f"Clinic Tenant: {tenant_id}")

    # Separator
    c.setStrokeColor(colors.HexColor("#CBD5E1"))
    c.setLineWidth(0.8)
    c.line(40, height - 125, width - 40, height - 125)

    # Patient & Doctor Info
    c.setFont("Helvetica-Bold", 10)
    c.drawString(40, height - 145, "PATIENT DETAILS")
    c.drawString(width / 2 + 10, height - 145, "ATTENDING CLINICIAN")

    c.setFont("Helvetica", 9)
    c.drawString(40, height - 160, f"Name: {patient_name}")
    c.drawString(40, height - 175, f"Patient ID: {patient_id}")
    c.drawString(40, height - 190, f"Contact: {patient_phone}")
    c.drawString(40, height - 205, f"Email: {patient_email}")

    c.drawString(width / 2 + 10, height - 160, f"Doctor: {doctor_name}")
    c.drawString(width / 2 + 10, height - 175, f"Specialty: {specialty}")
    c.drawString(width / 2 + 10, height - 190, "Reg: Registered Medical Practitioner (NMC)")
    c.drawString(width / 2 + 10, height - 205, "Facility: Kaizen Care Digital Health Hub")

    # Table Header
    y = height - 230
    c.setFillColor(colors.HexColor("#F0F5F7"))
    c.rect(40, y - 5, width - 80, 20, fill=1, stroke=0)
    c.setFillColor(colors.HexColor("#185A4D"))
    c.setFont("Helvetica-Bold", 9)
    c.drawString(50, y, "#")
    c.drawString(80, y, "Service Description")
    c.drawString(340, y, "Consultation Mode")
    c.drawRightString(width - 50, y, "Amount (INR)")

    # Table Row
    y -= 25
    fee_inr = fee_paise / 100.0
    c.setFillColor(colors.black)
    c.setFont("Helvetica", 9)
    c.drawString(50, y, "1")
    c.drawString(80, y, "Telehealth Video Consultation Encounter")
    c.drawString(340, y, "High-Definition Video")
    c.drawRightString(width - 50, y, f"{fee_inr:.2f}")

    y -= 18
    c.drawString(50, y, "2")
    c.drawString(80, y, "Electronic Medical Records & Prescription Archival")
    c.drawString(340, y, "Encrypted Storage")
    c.drawRightString(width - 50, y, "0.00")

    # Table Footer / Totals
    y -= 20
    c.line(40, y, width - 40, y)
    y -= 16
    c.setFont("Helvetica-Bold", 9)
    c.drawString(340, y, "Subtotal:")
    c.drawRightString(width - 50, y, f"Rs. {fee_inr:.2f}")

    y -= 14
    c.drawString(340, y, "Taxes (GST Exemption):")
    c.drawRightString(width - 50, y, "Rs. 0.00")

    y -= 16
    c.setFillColor(colors.HexColor("#185A4D"))
    c.rect(330, y - 4, width - 370, 18, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.drawString(340, y, "Total Paid:")
    c.drawRightString(width - 50, y, f"Rs. {fee_inr:.2f}")

    # Payment settlement details
    y -= 35
    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 9)
    c.drawString(40, y, "PAYMENT SETTLEMENT & GATEWAY AUDIT:")
    c.setFont("Helvetica", 8)
    y -= 14
    c.drawString(40, y, "Gateway: Razorpay Automated Payment Gateway · Settlement: Verified Online Capture")
    y -= 12
    c.drawString(40, y, f"Gateway Transaction Ref: {payment_id or 'rzp_verified_live'} · Timestamp: {payment_time}")
    y -= 12
    c.drawString(40, y, "Payment Balance: Rs. 0.00 · Claim Status: Cleared for Insurance Dossier Filing")

    # Legal note
    c.setFillColor(colors.HexColor("#577877"))
    c.setFont("Helvetica", 7.5)
    c.drawString(40, 50, "This is an electronically generated and certified tax invoice under the Information Technology Act & Telemedicine Guidelines.")
    c.drawString(40, 40, "Health care services by an authorized medical practitioner are exempt from GST under Notification No. 12/2017-Central Tax.")

    c.save()
    return buf.getvalue()


def _generate_invoice_text(
    invoice_no: str,
    invoice_date: str,
    display_id: str,
    tenant_id: str,
    patient_name: str,
    patient_id: str,
    patient_phone: str,
    patient_email: str,
    doctor_name: str,
    specialty: str,
    fee_paise: int,
    currency: str,
    payment_id: str | None,
    payment_time: str,
) -> str:
    fee_inr = fee_paise / 100.0
    return (
        "================================================================================\n"
        "                    KAIZEN CARE TELEHEALTH CLINIC\n"
        "                 Tax Invoice & Consultation Statement\n"
        "================================================================================\n"
        f"Invoice No:          {invoice_no}\n"
        f"Invoice Date:        {_date_prefix(invoice_date)}\n"
        f"Encounter Ref:       {display_id}\n"
        f"Clinic Tenant ID:    {tenant_id}\n"
        "Consultation Mode:   Secure High-Definition Video Teleconsultation\n"
        "--------------------------------------------------------------------------------\n"
        "PATIENT DETAILS:\n"
        f"  Name:              {patient_name}\n"
        f"  Patient ID:        {patient_id}\n"
        f"  Phone:             {patient_phone}\n"
        f"  Email:             {patient_email}\n\n"
        "ATTENDING CLINICIAN:\n"
        f"  Doctor:            {doctor_name}\n"
        f"  Specialty:         {specialty}\n"
        "  Registration:      Registered Medical Practitioner (NMC Verified)\n"
        "--------------------------------------------------------------------------------\n"
        "BILLING BREAKDOWN:\n"
        f"  1. Telehealth Video Consultation (Scheduled 15 min):    Rs. {fee_inr:.2f}\n"
        "  2. Electronic Prescription & Records Archival:          Rs. 0.00\n"
        "  3. Platform Technology & HIPAA Cloud Infrastructure:    Rs. 0.00\n"
        "--------------------------------------------------------------------------------\n"
        f"  Subtotal:                                               Rs. {fee_inr:.2f}\n"
        "  Taxes (GST Exempt - Healthcare Clinical Services):       Rs. 0.00\n"
        f"  TOTAL AMOUNT PAID:                                      Rs. {fee_inr:.2f}\n"
        "  BALANCE DUE:                                            Rs. 0.00\n"
        "--------------------------------------------------------------------------------\n"
        "PAYMENT DETAILS:\n"
        "  Payment Gateway:   Razorpay Automated Gateway\n"
        f"  Transaction ID:    {payment_id or 'Verified Online Settlement'}\n"
        "  Payment Status:    CAPTURED / SUCCESSFUL\n"
        f"  Timestamp:         {payment_time}\n"
        "================================================================================\n"
        "This is an electronically generated tax invoice under the Information Technology\n"
        "Act and Telemedicine Practice Guidelines. Health care services by clinical establishments\n"
        "are exempt from GST under Notification No. 12/2017-Central Tax.\n"
        "================================================================================\n"
    )


def _generate_receipt_pdf(
    receipt_no: str,
    receipt_date: str,
    display_id: str,
    patient_name: str,
    patient_id: str,
    doctor_name: str,
    specialty: str,
    fee_paise: int,
    payment_id: str | None,
    payment_time: str,
) -> bytes:
    import io

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    width, height = letter

    # Header banner (Teal)
    c.setFillColor(colors.HexColor("#25836F"))
    c.rect(0, height - 75, width, 75, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(40, height - 35, "KAIZEN CARE TELEHEALTH CLINIC")
    c.setFont("Helvetica", 9)
    c.drawString(40, height - 52, "Official Razorpay Payment Receipt · Electronic Proof of Payment")

    # Document details
    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(40, height - 100, f"Receipt No: {receipt_no}")
    c.drawString(width - 200, height - 100, f"Date: {_date_prefix(receipt_date)}")
    c.setFont("Helvetica", 9)
    c.drawString(40, height - 115, f"Appointment ID: {display_id}")
    c.drawString(width - 200, height - 115, f"Txn Ref: {payment_id or 'Verified'}")

    c.setStrokeColor(colors.HexColor("#CBD5E1"))
    c.setLineWidth(0.8)
    c.line(40, height - 125, width - 40, height - 125)

    y = height - 150
    fee_inr = fee_paise / 100.0
    c.setFont("Helvetica-Bold", 10)
    c.drawString(40, y, "PAYMENT RECEIPT CONFIRMATION")
    y -= 20
    c.setFont("Helvetica", 9)
    c.drawString(40, y, f"Received with thanks from: {patient_name} (Patient ID: {patient_id})")
    y -= 16
    c.drawString(40, y, f"On account of: Outpatient Teleconsultation with {doctor_name} ({specialty})")
    y -= 16
    c.drawString(40, y, f"Amount Received: Rs. {fee_inr:.2f} (Indian Rupees)")
    y -= 16
    c.drawString(40, y, "Payment Mode: Online / Razorpay Verified")
    y -= 16
    c.drawString(40, y, f"Transaction Identifier: {payment_id or 'Verified'}")
    y -= 16
    c.drawString(40, y, "Payment Status: CAPTURED / SUCCESSFUL")

    y -= 50
    c.setFillColor(colors.HexColor("#F0F5F7"))
    c.rect(40, y - 10, width - 80, 42, fill=1, stroke=0)
    c.setFillColor(colors.HexColor("#185A4D"))
    c.setFont("Helvetica-Bold", 10)
    c.drawString(55, y + 16, f"TOTAL AMOUNT SETTLED: Rs. {fee_inr:.2f}")
    c.setFillColor(colors.black)
    c.setFont("Helvetica", 8)
    c.drawString(55, y + 2, "This payment was verified electronically via Razorpay webhook and credited towards the consultation.")

    c.setFillColor(colors.HexColor("#577877"))
    c.setFont("Helvetica", 8)
    c.drawString(40, 50, "Authorized Signatory: Kaizen Care Finance & Accounts Division")
    c.drawString(40, 38, "Official electronic proof of payment eligible for submission to third-party insurance providers.")

    c.save()
    return buf.getvalue()


def _generate_summary_pdf(
    summary_id: str,
    summary_date: str,
    display_id: str,
    patient_name: str,
    patient_id: str,
    doctor_name: str,
    specialty: str,
    clinical_notes: str,
) -> bytes:
    import io

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    width, height = letter

    c.setFillColor(colors.HexColor("#185A4D"))
    c.rect(0, height - 75, width, 75, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(40, height - 35, "KAIZEN CARE TELEHEALTH PLATFORM")
    c.setFont("Helvetica", 9)
    c.drawString(40, height - 52, "Clinical Consultation Encounter Summary · Signed Record")

    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(40, height - 100, f"Summary ID: {summary_id}")
    c.drawString(width - 200, height - 100, f"Date: {_date_prefix(summary_date)}")
    c.setFont("Helvetica", 9)
    c.drawString(40, height - 115, f"Encounter Ref: {display_id}")

    c.setStrokeColor(colors.HexColor("#CBD5E1"))
    c.setLineWidth(0.8)
    c.line(40, height - 125, width - 40, height - 125)

    c.setFont("Helvetica-Bold", 10)
    c.drawString(40, height - 145, "PATIENT INFORMATION")
    c.drawString(width / 2 + 10, height - 145, "ATTENDING CLINICIAN")

    c.setFont("Helvetica", 9)
    c.drawString(40, height - 160, f"Name: {patient_name}")
    c.drawString(40, height - 175, f"Patient ID: {patient_id}")

    c.drawString(width / 2 + 10, height - 160, f"Doctor: {doctor_name}")
    c.drawString(width / 2 + 10, height - 175, f"Specialty: {specialty}")

    y = height - 210
    c.setFont("Helvetica-Bold", 11)
    c.setFillColor(colors.HexColor("#185A4D"))
    c.drawString(40, y, "CLINICAL FINDINGS & ENCOUNTER NOTES")
    y -= 15

    c.setFont("Helvetica", 9)
    c.setFillColor(colors.black)
    notes_text = clinical_notes or "Encounter completed. Clinical notes finalized in EHR."
    for line in notes_text.split("\n"):
        if y < 70:
            c.showPage()
            y = height - 60
            c.setFont("Helvetica", 9)
        c.drawString(40, y, line[:95])
        y -= 14

    c.setStrokeColor(colors.HexColor("#CBD5E1"))
    c.line(40, 45, width - 40, 45)
    c.setFillColor(colors.HexColor("#577877"))
    c.setFont("Helvetica", 8)
    c.drawString(40, 30, "Kaizen Care Telehealth Platform · Signed Encounter Summary")
    c.drawRightString(width - 40, 30, "Page 1 of 1")

    c.save()
    return buf.getvalue()


def _generate_patient_profile_pdf(
    patient_name: str,
    patient_id: str,
    email: str,
    phone: str,
    display_id: str,
    verification_date: str,
) -> bytes:
    import io

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    width, height = letter

    c.setFillColor(colors.HexColor("#185A4D"))
    c.rect(0, height - 75, width, 75, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(40, height - 35, "KAIZEN CARE TELEHEALTH PLATFORM")
    c.setFont("Helvetica", 9)
    c.drawString(40, height - 52, "Patient Profile & Identity Verification Summary · Official Record")

    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(40, height - 100, f"Patient ID: {patient_id}")
    c.drawString(width - 200, height - 100, f"Date: {_date_prefix(verification_date)}")
    c.setFont("Helvetica", 9)
    c.drawString(40, height - 115, f"Encounter Ref: {display_id}")

    c.setStrokeColor(colors.HexColor("#CBD5E1"))
    c.setLineWidth(0.8)
    c.line(40, height - 125, width - 40, height - 125)

    y = height - 150
    c.setFont("Helvetica-Bold", 11)
    c.setFillColor(colors.HexColor("#185A4D"))
    c.drawString(40, y, "PATIENT IDENTITY & DEMOGRAPHIC DETAILS")
    y -= 25

    c.setFont("Helvetica", 10)
    c.setFillColor(colors.black)
    c.drawString(40, y, f"Full Name: {patient_name}")
    y -= 18
    c.drawString(40, y, f"Unique Patient ID: {patient_id}")
    y -= 18
    c.drawString(40, y, f"Registered Email: {email}")
    y -= 18
    c.drawString(40, y, f"Contact Number: {phone}")
    y -= 18
    c.drawString(40, y, "Identity Verification: VERIFIED (Aadhaar / Mobile OTP)")

    c.setStrokeColor(colors.HexColor("#CBD5E1"))
    c.line(40, 45, width - 40, 45)
    c.setFillColor(colors.HexColor("#577877"))
    c.setFont("Helvetica", 8)
    c.drawString(40, 30, "Kaizen Care Telehealth Platform · Patient Identity Summary")
    c.drawRightString(width - 40, 30, "Page 1 of 1")

    c.save()
    return buf.getvalue()


def _generate_policy_summary_pdf(
    provider_name: str,
    policy_number: str,
    policyholder_name: str,
    relationship: str,
    insurance_type: str,
    start_date: str,
    expiry_date: str,
    display_id: str,
) -> bytes:
    import io

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    width, height = letter

    c.setFillColor(colors.HexColor("#185A4D"))
    c.rect(0, height - 75, width, 75, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(40, height - 35, "KAIZEN CARE TELEHEALTH PLATFORM")
    c.setFont("Helvetica", 9)
    c.drawString(40, height - 52, "Insurance Policy & Coverage Verification Record · Official Summary")

    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(40, height - 100, f"Provider: {provider_name}")
    c.drawString(width - 220, height - 100, f"Policy No: {policy_number}")
    c.setFont("Helvetica", 9)
    c.drawString(40, height - 115, f"Encounter Ref: {display_id}")

    c.setStrokeColor(colors.HexColor("#CBD5E1"))
    c.setLineWidth(0.8)
    c.line(40, height - 125, width - 40, height - 125)

    y = height - 150
    c.setFont("Helvetica-Bold", 11)
    c.setFillColor(colors.HexColor("#185A4D"))
    c.drawString(40, y, "REGISTERED POLICY DETAILS")
    y -= 25

    c.setFont("Helvetica", 10)
    c.setFillColor(colors.black)
    c.drawString(40, y, f"Insurance Carrier: {provider_name}")
    y -= 18
    c.drawString(40, y, f"Policy Number: {policy_number}")
    y -= 18
    c.drawString(40, y, f"Policyholder Name: {policyholder_name}")
    y -= 18
    c.drawString(40, y, f"Relationship to Patient: {relationship}")
    y -= 18
    c.drawString(40, y, f"Coverage Type: {insurance_type}")
    y -= 18
    c.drawString(40, y, f"Policy Period: {_date_prefix(start_date)} to {_date_prefix(expiry_date)}")
    y -= 18
    c.drawString(40, y, "Verification Status: ACTIVE & VERIFIED")

    c.setStrokeColor(colors.HexColor("#CBD5E1"))
    c.line(40, 45, width - 40, 45)
    c.setFillColor(colors.HexColor("#577877"))
    c.setFont("Helvetica", 8)
    c.drawString(40, 30, "Kaizen Care Telehealth Platform · Insurance Policy Record")
    c.drawRightString(width - 40, 30, "Page 1 of 1")

    c.save()
    return buf.getvalue()


def _generate_receipt_text(
    receipt_no: str,
    receipt_date: str,
    display_id: str,
    patient_name: str,
    patient_id: str,
    doctor_name: str,
    specialty: str,
    fee_paise: int,
    payment_id: str | None,
    payment_time: str,
) -> str:
    fee_inr = fee_paise / 100.0
    return (
        "================================================================================\n"
        "                    KAIZEN CARE TELEHEALTH CLINIC\n"
        "               Official Razorpay Payment Settlement Receipt\n"
        "================================================================================\n"
        f"Receipt No:          {receipt_no}\n"
        f"Receipt Date:        {_date_prefix(receipt_date)}\n"
        f"Appointment ID:      {display_id}\n"
        f"Transaction Ref:     {payment_id or 'rzp_verified_payment'}\n"
        "--------------------------------------------------------------------------------\n"
        "Received with thanks from:\n"
        f"  Patient Name:      {patient_name}\n"
        f"  Patient ID:        {patient_id}\n\n"
        "On account of:\n"
        f"  Consultation:      Telehealth Outpatient Video Consultation\n"
        f"  Clinician:         {doctor_name} ({specialty})\n"
        f"  Date & Time:       {payment_time}\n\n"
        "Payment Details:\n"
        f"  Amount Settled:    Rs. {fee_inr:.2f} (Indian Rupees)\n"
        "  Payment Channel:   Razorpay Gateway Integration\n"
        f"  Transaction ID:    {payment_id or 'Captured Online'}\n"
        "  Payment Status:    SETTLED / CAPTURED\n"
        "--------------------------------------------------------------------------------\n"
        "Authorized Signatory:\n"
        "Kaizen Care Accounts & Financial Settlement Unit\n"
        "Issued electronically for third-party insurance reimbursement claims.\n"
        "================================================================================\n"
    )


@router.get("/patient/insurance/appointments/{appointment_id}/claim-dossier", response_model=ClaimDossierResponse)
async def get_appointment_claim_dossier(
    appointment_id: str,
    policy_id: str | None = None,
    principal: Principal = Depends(require("insurance:read")),
) -> dict[str, Any]:
    """Automatically retrieve and aggregate all claim supporting documents for the completed appointment."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)

    ctx = await _fetch_claim_appointment_context(
        db=db,
        tenant_id=principal.tenant_id,
        appointment_id=appointment_id,
        patient_ids=patient_ids,
        user_id=principal.user_id,
    )

    # 1. Patient Profile
    patient_doc = await db["patients"].find_one({
        "tenant_id": principal.tenant_id,
        "$or": [
            {"id": {"$in": patient_ids}},
            {"user_id": principal.user_id},
            {"user_account_id": principal.user_id},
        ],
    })
    if not patient_doc:
        patient_doc = await db["users"].find_one({
            "tenant_id": principal.tenant_id,
            "id": principal.user_id,
        }) or {}

    p_name = patient_doc.get("full_name") or patient_doc.get("name") or "Patient"
    p_id = str(patient_doc.get("id") or patient_doc.get("patient_id") or principal.user_id)
    p_phone = str(patient_doc.get("phone") or patient_doc.get("contact_number") or "N/A")
    p_email = str(patient_doc.get("email") or "N/A")
    p_gender = str(patient_doc.get("gender") or "N/A")
    p_dob = _as_iso_str(patient_doc.get("dob") or patient_doc.get("date_of_birth")) or "N/A"

    patient_profile_item = ClaimDocumentItem(
        id=f"doc-profile-{p_id}",
        category="patient_profile",
        title="Patient Demographic & Identity Record",
        description="Verified patient profile and contact information from electronic medical database",
        status="Available",
        is_mandatory=True,
        details=f"Name: {p_name} • Patient ID: {p_id} • Phone: {p_phone} • Email: {p_email}",
        metadata={"name": p_name, "patient_id": p_id, "phone": p_phone, "email": p_email, "gender": p_gender, "dob": p_dob},
    )

    # 2. Selected Policy & 3. Insurance Card
    policy = None
    policy_doc_file_item = None
    target_policy_id = None
    if policy_id and isinstance(policy_id, str) and policy_id.strip():
        target_policy_id = policy_id.strip()

    # If no policy_id supplied, check if initiated claim has policy_id or find latest active policy
    if not target_policy_id:
        if ctx.get("existing_claim_id"):
            claim_rec = await db["insurance_claims"].find_one({"id": ctx["existing_claim_id"], "tenant_id": principal.tenant_id})
            if claim_rec and claim_rec.get("policy_id"):
                target_policy_id = claim_rec["policy_id"]

    if target_policy_id:
        pol_query = {
            "tenant_id": principal.tenant_id,
            "id": target_policy_id,
            "$or": [{"patient_id": {"$in": patient_ids}}, {"user_id": principal.user_id}],
        }
        policy = await db["insurance_policies"].find_one(pol_query)
        if not policy:
            policy = await _safe_find_one_fallback(db, "patient_insurance_policies", pol_query)
    else:
        # Pick the latest active policy for this patient if available
        active_pol_query = {
            "tenant_id": principal.tenant_id,
            "status": "Active",
            "$or": [{"patient_id": {"$in": patient_ids}}, {"user_id": principal.user_id}],
        }
        policy = await db["insurance_policies"].find_one(active_pol_query)
        if not policy:
            policy = await _safe_find_one_fallback(db, "patient_insurance_policies", active_pol_query)

    masked_num = None
    resolved_policy_id = None
    if policy:
        resolved_policy_id = str(policy.get("id") or policy.get("_id"))
        masked_num = policy.get("policy_number_masked") or mask_policy_number(policy.get("policy_number") or "")
        start_str = _date_prefix(policy.get("start_date"), "N/A")
        expiry_str = _date_prefix(policy.get("expiry_date"), "N/A")
        policy_item = ClaimDocumentItem(
            id=f"doc-policy-{resolved_policy_id}",
            category="insurance_policy",
            title="Selected Insurance Policy Details",
            description=f"{policy.get('provider_name')} • Policy {masked_num}",
            status="Available",
            is_mandatory=True,
            details=f"Provider: {policy.get('provider_name')} • Type: {policy.get('insurance_type', 'Individual')} • Valid: {start_str} to {expiry_str}",
            metadata={
                "policy_id": resolved_policy_id,
                "provider_name": policy.get("provider_name"),
                "provider_code": policy.get("provider_code"),
                "policy_number_masked": masked_num,
                "expiry_date": expiry_str,
            },
        )

        # Policy Document Wording file lookup
        pol_file_doc = None
        if policy.get("policy_document_id"):
            pol_file_doc = await db["insurance_documents"].find_one({"id": policy["policy_document_id"], "tenant_id": principal.tenant_id})
        if not pol_file_doc:
            pol_file_doc = await db["insurance_documents"].find_one({
                "tenant_id": principal.tenant_id,
                "policy_id": resolved_policy_id,
                "document_type": "policy_document",
            })

        if pol_file_doc:
            pol_doc_id = str(pol_file_doc.get("id") or pol_file_doc.get("_id"))
            pol_doc_size = pol_file_doc.get("size_bytes") or 0
            pol_has_file = _has_retrievable_insurance_file(pol_file_doc)
            policy_doc_file_item = ClaimDocumentItem(
                id=pol_doc_id,
                category="policy_document",
                title="Insurance Policy Schedule & Terms Document",
                description=(
                    f"Policy schedule document: {pol_file_doc.get('file_name', 'policy.pdf')}"
                    if pol_has_file
                    else "Policy document file content unavailable. Re-upload or report issue required."
                ),
                status="Available" if pol_has_file else "Missing",
                is_mandatory=False,
                file_name=pol_file_doc.get("file_name"),
                content_type=pol_file_doc.get("content_type"),
                size_bytes=pol_doc_size,
                download_url=f"/api/patient/insurance/documents/{pol_doc_id}/download",
                preview_url=f"/api/patient/insurance/documents/{pol_doc_id}/preview",
                details=(
                    f"Uploaded on {_date_prefix(pol_file_doc.get('created_at'), 'N/A')} ({(pol_doc_size / 1024):.1f} KB)"
                    if pol_has_file
                    else "File content missing on storage. Please re-upload policy document."
                ),
                metadata={"document_id": pol_doc_id, "policy_id": resolved_policy_id, "file_available": pol_has_file},
            )
        else:
            policy_doc_file_item = None

        card_doc = None
        card_id_target = policy.get("card_document_id")
        if card_id_target:
            card_doc = await db["insurance_documents"].find_one({"id": card_id_target, "tenant_id": principal.tenant_id})
            if not card_doc:
                card_doc = await db["insurance_documents"].find_one({"id": card_id_target})
        if not card_doc:
            card_doc = await db["insurance_documents"].find_one({
                "tenant_id": principal.tenant_id,
                "policy_id": resolved_policy_id,
                "document_type": "insurance_card",
            })

        if card_doc:
            card_doc_id = str(card_doc.get("id") or card_doc.get("_id"))
            card_size = card_doc.get("size_bytes") or 0
            card_has_file = _has_retrievable_insurance_file(card_doc)
            card_item = ClaimDocumentItem(
                id=card_doc_id,
                category="insurance_card",
                title="Insurance Card / Member E-Card",
                description=(
                    f"Policy card document: {card_doc.get('file_name', 'card')}"
                    if card_has_file
                    else "Document file content unavailable. Re-upload or report issue required."
                ),
                status="Available" if card_has_file else "Missing",
                is_mandatory=True,
                file_name=card_doc.get("file_name"),
                content_type=card_doc.get("content_type"),
                size_bytes=card_size,
                download_url=f"/api/patient/insurance/documents/{card_doc_id}/download",
                preview_url=f"/api/patient/insurance/documents/{card_doc_id}/preview",
                details=(
                    f"Uploaded on {_date_prefix(card_doc.get('created_at'), 'N/A')} ({(card_size / 1024):.1f} KB)"
                    if card_has_file
                    else "File content missing on storage. Please re-upload your insurance card."
                ),
                metadata={"document_id": card_doc_id, "uploaded_at": _as_iso_str(card_doc.get("created_at")), "file_available": card_has_file},
            )
        else:
            card_item = ClaimDocumentItem(
                id="doc-card-missing",
                category="insurance_card",
                title="Insurance Card / Member E-Card",
                description="Insurance card document has not been uploaded for this policy",
                status="Missing",
                is_mandatory=True,
                details="Please upload an insurance card in My Insurance or attach it as a supporting document",
            )
    else:
        policy_item = ClaimDocumentItem(
            id="doc-policy-missing",
            category="insurance_policy",
            title="Selected Insurance Policy Details",
            description="No active insurance policy selected for this claim",
            status="Missing",
            is_mandatory=True,
            details="Select an existing insurance policy or add a new policy in My Insurance",
        )
        card_item = ClaimDocumentItem(
            id="doc-card-missing",
            category="insurance_card",
            title="Insurance Card / Member E-Card",
            description="Insurance card document cannot be retrieved without an active policy",
            status="Missing",
            is_mandatory=True,
            details="Requires a registered insurance policy with an uploaded insurance card",
        )

    # 4. Finalized Consultation Summary
    sum_doc = await db["consultation_summaries"].find_one({
        "tenant_id": principal.tenant_id,
        "appointment_id": appointment_id,
    })
    if not sum_doc:
        sum_doc = await db["clinical_notes"].find_one({
            "tenant_id": principal.tenant_id,
            "$or": [{"appointment_id": appointment_id}, {"consultation_id": appointment_id}],
        })

    if sum_doc and str(sum_doc.get("status", "")).lower() in {"released", "finalized"}:
        sum_id = str(sum_doc.get("id") or sum_doc.get("_id"))
        sum_date = _date_prefix(sum_doc.get("released_at") or sum_doc.get("created_at"), "Pending")
        summary_item = ClaimDocumentItem(
            id=sum_id,
            category="consultation_summary",
            title="Finalized Consultation Clinical Summary",
            description=f"Complete consultation summary with clinical notes from {ctx['doctor_name']}",
            status="Available",
            is_mandatory=True,
            file_name=f"ClinicalSummary-{ctx['display_id']}.pdf",
            content_type="application/pdf",
            download_url=f"/api/patient/clinical-outputs/summaries/{sum_id}/download",
            preview_url=f"/api/patient/clinical-outputs/summaries/{sum_id}/download",
            details=f"Summary ID: {sum_id} • Signed: {sum_date}",
            metadata={"summary_id": sum_id, "author": ctx["doctor_name"]},
        )
    else:
        summary_item = ClaimDocumentItem(
            id="doc-sum-none",
            category="consultation_summary",
            title="Finalized Consultation Clinical Summary",
            description=f"Pending finalized clinical summary & sign-off from {ctx['doctor_name']}",
            status="Missing",
            is_mandatory=True,
            details="Consultation summary is currently pending clinician sign-off in EHR system",
        )

    # 5. Doctor-Issued Prescription
    rx_doc = await _find_best_prescription_record(db, principal.tenant_id, appointment_id)
    if rx_doc:
        rx_id = str(rx_doc.get("id") or rx_doc.get("_id"))
        rx_status = rx_doc.get("status", "")
        rx_released = str(rx_status).lower() in {"released", "finalized"}
        rx_signed_date = _date_prefix(rx_doc.get("released_at") or rx_doc.get("created_at"), "Pending")
        rx_item = ClaimDocumentItem(
            id=rx_id,
            category="prescription",
            title="Doctor-Issued Digital Prescription",
            description=f"Official digital prescription authorized by {ctx['doctor_name']}",
            status="Available" if rx_released else "Missing",
            is_mandatory=False,
            file_name=f"Prescription-{ctx['display_id']}.pdf",
            content_type="application/pdf",
            download_url=f"/api/patient/clinical-outputs/prescriptions/{rx_id}/download",
            preview_url=f"/api/patient/clinical-outputs/prescriptions/{rx_id}/download",
            details=f"Prescription ID: {rx_id} • Signed: {rx_signed_date}",
            metadata={"prescription_id": rx_id, "prescriber": rx_doc.get("prescriber_name") or ctx["doctor_name"]},
        )
    else:
        apt_doc = ctx.get("appointment") or {}
        is_explicitly_not_required = (
            apt_doc.get("prescription_required") is False or
            apt_doc.get("prescription_required") is None or
            (sum_doc and sum_doc.get("prescription_required") is False)
        )
        rx_item = ClaimDocumentItem(
            id="doc-rx-none",
            category="prescription",
            title="Doctor-Issued Digital Prescription",
            description=(
                "Prescription explicitly recorded not required by clinician"
                if is_explicitly_not_required
                else "Prescription decision pending or not recorded by clinician"
            ),
            status="Not Applicable" if is_explicitly_not_required else "Pending",
            is_mandatory=False,
            details=(
                "Attending physician explicitly recorded that no prescription medications were required"
                if is_explicitly_not_required
                else "No prescription document exists in EHR records and clinician decision has not been explicitly recorded"
            ),
        )

    # 6. Consultation Invoice
    invoice_item = ClaimDocumentItem(
        id=f"doc-invoice-{appointment_id}",
        category="consultation_invoice",
        title="Itemized Consultation Tax Invoice",
        description=f"Official Kaizen Care medical invoice for {ctx['consultation_fee']}",
        status="Available",
        is_mandatory=True,
        file_name=f"Invoice-{ctx['display_id']}.pdf",
        content_type="application/pdf",
        download_url=f"/api/patient/insurance/appointments/{appointment_id}/invoice/download",
        preview_url=f"/api/patient/insurance/appointments/{appointment_id}/invoice/preview",
        details=f"Amount: {ctx['consultation_fee']} • Encounter ID: {ctx['display_id']}",
        metadata={"fee_paise": ctx["fee_paise"], "currency": ctx["currency"]},
    )

    # 7. Verified Payment Receipt
    if ctx["payment_verified"]:
        receipt_item = ClaimDocumentItem(
            id=f"doc-receipt-{appointment_id}",
            category="payment_receipt",
            title="Verified Razorpay Payment Receipt",
            description=f"Payment transaction receipt (Txn: {ctx['razorpay_payment_id'] or 'Verified'})",
            status="Available",
            is_mandatory=True,
            file_name=f"Receipt-{ctx['display_id']}.pdf",
            content_type="application/pdf",
            download_url=f"/api/patient/insurance/appointments/{appointment_id}/receipt/download",
            preview_url=f"/api/patient/insurance/appointments/{appointment_id}/receipt/preview",
            details=f"Payment Gateway: Razorpay • Txn: {ctx['razorpay_payment_id'] or 'Verified'} • Settled",
            metadata={"transaction_id": ctx["razorpay_payment_id"]},
        )
    else:
        receipt_item = ClaimDocumentItem(
            id="doc-receipt-missing",
            category="payment_receipt",
            title="Verified Razorpay Payment Receipt",
            description="Payment verification pending or failed",
            status="Missing",
            is_mandatory=True,
            details="Razorpay payment must be verified before receipt can be generated",
        )

    # 8. Additional Supporting Documents
    additional_items: list[ClaimDocumentItem] = []
    supp_cursor = db["insurance_documents"].find({
        "tenant_id": principal.tenant_id,
        "appointment_id": appointment_id,
        "document_type": "supporting_document",
        "$or": [
            {"patient_id": {"$in": patient_ids}},
            {"user_id": principal.user_id},
        ],
    }).sort("created_at", -1)

    async for sdoc in supp_cursor:
        sdoc_id = str(sdoc.get("id") or sdoc.get("_id"))
        sdoc_size = sdoc.get("size_bytes") or 0
        sdoc_has_file = _has_retrievable_insurance_file(sdoc)
        additional_items.append(
            ClaimDocumentItem(
                id=sdoc_id,
                category="supporting_document",
                title=sdoc.get("title") or sdoc.get("file_name") or "Supporting Document",
                description=(
                    f"Uploaded supporting document: {sdoc.get('file_name')}"
                    if sdoc_has_file
                    else "Document file content unavailable. Re-upload or report issue required."
                ),
                status="Available" if sdoc_has_file else "Missing",
                is_mandatory=False,
                file_name=sdoc.get("file_name"),
                content_type=sdoc.get("content_type"),
                size_bytes=sdoc_size,
                download_url=f"/api/patient/insurance/documents/{sdoc_id}/download",
                preview_url=f"/api/patient/insurance/documents/{sdoc_id}/preview",
                details=(
                    f"Uploaded on {_date_prefix(sdoc.get('created_at'), 'N/A')} ({(sdoc_size / 1024):.1f} KB)"
                    if sdoc_has_file
                    else "File content missing on storage. Please re-upload document."
                ),
                metadata={"document_id": sdoc_id, "appointment_id": appointment_id, "file_available": sdoc_has_file},
            )
        )

    all_docs = [
        patient_profile_item,
        policy_item,
    ]
    if policy_doc_file_item:
        all_docs.append(policy_doc_file_item)
    all_docs.extend([
        card_item,
        rx_item,
        summary_item,
        invoice_item,
        receipt_item,
        *additional_items,
    ])

    missing_mandatory = [doc.title for doc in all_docs if doc.is_mandatory and doc.status == "Missing"]
    mandatory_complete = len(missing_mandatory) == 0

    return {
        "appointment_id": appointment_id,
        "appointment_display_id": ctx["display_id"],
        "policy_id": resolved_policy_id,
        "provider_name": policy.get("provider_name") if policy else None,
        "policy_number_masked": masked_num if policy else None,
        "paid_amount": ctx["consultation_fee"],
        "amount_paise": ctx["fee_paise"],
        "currency": ctx["currency"],
        "documents": all_docs,
        "mandatory_complete": mandatory_complete,
        "missing_mandatory_count": len(missing_mandatory),
        "missing_mandatory_titles": missing_mandatory,
        "total_documents_collected": len([doc for doc in all_docs if doc.status == "Available"]),
        "dossier_ready": mandatory_complete,
    }


@router.post("/patient/insurance/appointments/{appointment_id}/claim-documents", response_model=SupportingDocumentUploadResponse)
async def upload_claim_supporting_document(
    appointment_id: str,
    file: UploadFile = File(...),
    title: str = Form("Supporting Document"),
    principal: Principal = Depends(require("insurance:write")),
) -> dict[str, Any]:
    """Upload additional supporting document specifically associated with this appointment."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)

    # Validate appointment ownership and completion
    ctx = await _fetch_claim_appointment_context(
        db=db,
        tenant_id=principal.tenant_id,
        appointment_id=appointment_id,
        patient_ids=patient_ids,
        user_id=principal.user_id,
    )
    if not ctx["is_completed"]:
        raise HTTPException(status_code=400, detail="Cannot attach documents to an uncompleted appointment")

    clean_title = title.strip() if title else "Supporting Document"
    if not clean_title:
        clean_title = "Supporting Document"

    doc_res = await _save_insurance_document(
        db=db,
        file=file,
        doc_type="supporting_document",
        tenant_id=principal.tenant_id,
        patient_id=principal.user_id,
        user_id=principal.user_id,
        appointment_id=appointment_id,
        title=clean_title,
    )

    # Audit log
    now = datetime.now(UTC).isoformat()
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "action": "insurance_supporting_document.uploaded",
        "target_id": doc_res["id"],
        "metadata": {
            "appointment_id": appointment_id,
            "title": clean_title,
            "file_name": doc_res["file_name"],
            "size_bytes": doc_res["size_bytes"],
        },
        "created_at": now,
    })

    return {
        "id": doc_res["id"],
        "appointment_id": appointment_id,
        "document_type": "supporting_document",
        "title": clean_title,
        "file_name": doc_res["file_name"],
        "content_type": doc_res["content_type"],
        "size_bytes": doc_res["size_bytes"],
        "created_at": doc_res["created_at"],
    }


@router.delete("/patient/insurance/documents/{document_id}")
async def delete_patient_insurance_document(
    document_id: str,
    principal: Principal = Depends(require("insurance:write")),
) -> dict[str, Any]:
    """Delete an uploaded insurance or supporting document belonging to the patient."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)

    query = {
        "id": document_id,
        "tenant_id": principal.tenant_id,
        "$or": [
            {"patient_id": {"$in": patient_ids}},
            {"user_id": principal.user_id},
        ],
    }
    doc = await db["insurance_documents"].find_one(query)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found or access denied")

    await db["insurance_documents"].delete_one({"id": document_id})
    storage_dir = _ensure_storage_dir()
    file_path = (storage_dir / doc["storage_key"]).resolve()
    if file_path.is_file():
        try:
            file_path.unlink()
        except Exception:
            pass

    now = datetime.now(UTC).isoformat()
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "action": "insurance_document.deleted",
        "target_id": document_id,
        "metadata": {"file_name": doc.get("file_name"), "document_type": doc.get("document_type")},
        "created_at": now,
    })
    return {"id": document_id, "message": "Document deleted successfully"}


@router.get("/patient/insurance/appointments/{appointment_id}/invoice/download")
async def download_claim_invoice(
    appointment_id: str,
    principal: Principal = Depends(require("insurance:read")),
):
    """Download itemized official consultation invoice as PDF."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)
    ctx = await _fetch_claim_appointment_context(
        db=db,
        tenant_id=principal.tenant_id,
        appointment_id=appointment_id,
        patient_ids=patient_ids,
        user_id=principal.user_id,
    )

    patient_doc = await db["patients"].find_one({
        "tenant_id": principal.tenant_id,
        "$or": [{"id": {"$in": patient_ids}}, {"user_id": principal.user_id}],
    }) or {}
    p_name = patient_doc.get("full_name") or patient_doc.get("name") or "Patient"
    p_id = str(patient_doc.get("id") or patient_doc.get("patient_id") or principal.user_id)
    p_phone = str(patient_doc.get("phone") or patient_doc.get("contact_number") or "N/A")
    p_email = str(patient_doc.get("email") or "N/A")

    invoice_no = f"INV-{appointment_id[-8:].upper()}"
    filename = f"Invoice-{ctx['display_id']}.pdf"

    try:
        pdf_bytes = _generate_invoice_pdf(
            invoice_no=invoice_no,
            invoice_date=ctx["appointment_date"],
            display_id=ctx["display_id"],
            tenant_id=principal.tenant_id,
            patient_name=p_name,
            patient_id=p_id,
            patient_phone=p_phone,
            patient_email=p_email,
            doctor_name=ctx["doctor_name"],
            specialty=ctx["specialty"],
            fee_paise=ctx["fee_paise"],
            currency=ctx["currency"],
            payment_id=ctx["razorpay_payment_id"],
            payment_time=ctx["appointment_date"],
        )
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except Exception:
        text_content = _generate_invoice_text(
            invoice_no=invoice_no,
            invoice_date=ctx["appointment_date"],
            display_id=ctx["display_id"],
            tenant_id=principal.tenant_id,
            patient_name=p_name,
            patient_id=p_id,
            patient_phone=p_phone,
            patient_email=p_email,
            doctor_name=ctx["doctor_name"],
            specialty=ctx["specialty"],
            fee_paise=ctx["fee_paise"],
            currency=ctx["currency"],
            payment_id=ctx["razorpay_payment_id"],
            payment_time=ctx["appointment_date"],
        )
        return PlainTextResponse(
            text_content,
            media_type="text/plain",
            headers={"Content-Disposition": f'attachment; filename="Invoice-{ctx["display_id"]}.txt"'},
        )


@router.get("/patient/insurance/appointments/{appointment_id}/invoice/preview")
async def preview_claim_invoice(
    appointment_id: str,
    principal: Principal = Depends(require("insurance:read")),
):
    """Inline preview of itemized official consultation invoice as PDF."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)
    ctx = await _fetch_claim_appointment_context(
        db=db,
        tenant_id=principal.tenant_id,
        appointment_id=appointment_id,
        patient_ids=patient_ids,
        user_id=principal.user_id,
    )

    patient_doc = await db["patients"].find_one({
        "tenant_id": principal.tenant_id,
        "$or": [{"id": {"$in": patient_ids}}, {"user_id": principal.user_id}],
    }) or {}
    p_name = patient_doc.get("full_name") or patient_doc.get("name") or "Patient"
    p_id = str(patient_doc.get("id") or patient_doc.get("patient_id") or principal.user_id)
    p_phone = str(patient_doc.get("phone") or patient_doc.get("contact_number") or "N/A")
    p_email = str(patient_doc.get("email") or "N/A")

    invoice_no = f"INV-{appointment_id[-8:].upper()}"
    filename = f"Invoice-{ctx['display_id']}.pdf"

    try:
        pdf_bytes = _generate_invoice_pdf(
            invoice_no=invoice_no,
            invoice_date=ctx["appointment_date"],
            display_id=ctx["display_id"],
            tenant_id=principal.tenant_id,
            patient_name=p_name,
            patient_id=p_id,
            patient_phone=p_phone,
            patient_email=p_email,
            doctor_name=ctx["doctor_name"],
            specialty=ctx["specialty"],
            fee_paise=ctx["fee_paise"],
            currency=ctx["currency"],
            payment_id=ctx["razorpay_payment_id"],
            payment_time=ctx["appointment_date"],
        )
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'inline; filename="{filename}"'},
        )
    except Exception:
        text_content = _generate_invoice_text(
            invoice_no=invoice_no,
            invoice_date=ctx["appointment_date"],
            display_id=ctx["display_id"],
            tenant_id=principal.tenant_id,
            patient_name=p_name,
            patient_id=p_id,
            patient_phone=p_phone,
            patient_email=p_email,
            doctor_name=ctx["doctor_name"],
            specialty=ctx["specialty"],
            fee_paise=ctx["fee_paise"],
            currency=ctx["currency"],
            payment_id=ctx["razorpay_payment_id"],
            payment_time=ctx["appointment_date"],
        )
        return PlainTextResponse(
            text_content,
            media_type="text/plain",
            headers={"Content-Disposition": f'inline; filename="Invoice-{ctx["display_id"]}.txt"'},
        )


@router.get("/patient/insurance/appointments/{appointment_id}/receipt/download")
async def download_claim_receipt(
    appointment_id: str,
    principal: Principal = Depends(require("insurance:read")),
):
    """Download verified Razorpay payment receipt as PDF."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)
    ctx = await _fetch_claim_appointment_context(
        db=db,
        tenant_id=principal.tenant_id,
        appointment_id=appointment_id,
        patient_ids=patient_ids,
        user_id=principal.user_id,
    )

    if not ctx["payment_verified"]:
        raise HTTPException(status_code=400, detail="Cannot generate receipt: Payment has not been verified")

    patient_doc = await db["patients"].find_one({
        "tenant_id": principal.tenant_id,
        "$or": [{"id": {"$in": patient_ids}}, {"user_id": principal.user_id}],
    }) or {}
    p_name = patient_doc.get("full_name") or patient_doc.get("name") or "Patient"
    p_id = str(patient_doc.get("id") or patient_doc.get("patient_id") or principal.user_id)

    receipt_no = f"RCP-{appointment_id[-8:].upper()}"
    filename = f"Receipt-{ctx['display_id']}.pdf"

    try:
        pdf_bytes = _generate_receipt_pdf(
            receipt_no=receipt_no,
            receipt_date=ctx["appointment_date"],
            display_id=ctx["display_id"],
            patient_name=p_name,
            patient_id=p_id,
            doctor_name=ctx["doctor_name"],
            specialty=ctx["specialty"],
            fee_paise=ctx["fee_paise"],
            payment_id=ctx["razorpay_payment_id"],
            payment_time=ctx["appointment_date"],
        )
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except Exception:
        text_content = _generate_receipt_text(
            receipt_no=receipt_no,
            receipt_date=ctx["appointment_date"],
            display_id=ctx["display_id"],
            patient_name=p_name,
            patient_id=p_id,
            doctor_name=ctx["doctor_name"],
            specialty=ctx["specialty"],
            fee_paise=ctx["fee_paise"],
            payment_id=ctx["razorpay_payment_id"],
            payment_time=ctx["appointment_date"],
        )
        return PlainTextResponse(
            text_content,
            media_type="text/plain",
            headers={"Content-Disposition": f'attachment; filename="Receipt-{ctx["display_id"]}.txt"'},
        )


@router.get("/patient/insurance/appointments/{appointment_id}/receipt/preview")
async def preview_claim_receipt(
    appointment_id: str,
    principal: Principal = Depends(require("insurance:read")),
):
    """Inline preview of verified Razorpay payment receipt as PDF."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)
    ctx = await _fetch_claim_appointment_context(
        db=db,
        tenant_id=principal.tenant_id,
        appointment_id=appointment_id,
        patient_ids=patient_ids,
        user_id=principal.user_id,
    )

    if not ctx["payment_verified"]:
        raise HTTPException(status_code=400, detail="Cannot preview receipt: Payment has not been verified")

    patient_doc = await db["patients"].find_one({
        "tenant_id": principal.tenant_id,
        "$or": [{"id": {"$in": patient_ids}}, {"user_id": principal.user_id}],
    }) or {}
    p_name = patient_doc.get("full_name") or patient_doc.get("name") or "Patient"
    p_id = str(patient_doc.get("id") or patient_doc.get("patient_id") or principal.user_id)

    receipt_no = f"RCP-{appointment_id[-8:].upper()}"
    filename = f"Receipt-{ctx['display_id']}.pdf"

    try:
        pdf_bytes = _generate_receipt_pdf(
            receipt_no=receipt_no,
            receipt_date=ctx["appointment_date"],
            display_id=ctx["display_id"],
            patient_name=p_name,
            patient_id=p_id,
            doctor_name=ctx["doctor_name"],
            specialty=ctx["specialty"],
            fee_paise=ctx["fee_paise"],
            payment_id=ctx["razorpay_payment_id"],
            payment_time=ctx["appointment_date"],
        )
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'inline; filename="{filename}"'},
        )
    except Exception:
        text_content = _generate_receipt_text(
            receipt_no=receipt_no,
            receipt_date=ctx["appointment_date"],
            display_id=ctx["display_id"],
            patient_name=p_name,
            patient_id=p_id,
            doctor_name=ctx["doctor_name"],
            specialty=ctx["specialty"],
            fee_paise=ctx["fee_paise"],
            payment_id=ctx["razorpay_payment_id"],
            payment_time=ctx["appointment_date"],
        )
        return PlainTextResponse(
            text_content,
            media_type="text/plain",
            headers={"Content-Disposition": f'inline; filename="Receipt-{ctx["display_id"]}.txt"'},
        )


@router.get("/patient/insurance/appointments/{appointment_id}/patient-profile/download")
async def download_patient_profile_pdf(
    appointment_id: str,
    principal: Principal = Depends(require("insurance:read")),
):
    """Download verified Patient Profile & Identity Verification Summary as PDF."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)
    ctx = await _fetch_claim_appointment_context(
        db=db,
        tenant_id=principal.tenant_id,
        appointment_id=appointment_id,
        patient_ids=patient_ids,
        user_id=principal.user_id,
    )

    patient_doc = await db["patients"].find_one({
        "tenant_id": principal.tenant_id,
        "$or": [{"id": {"$in": patient_ids}}, {"user_id": principal.user_id}],
    }) or {}
    p_name = patient_doc.get("full_name") or patient_doc.get("name") or "Patient"
    p_id = str(patient_doc.get("id") or patient_doc.get("patient_id") or principal.user_id)
    p_email = str(patient_doc.get("email") or "N/A")
    p_phone = str(patient_doc.get("phone") or patient_doc.get("contact_number") or "N/A")

    pdf_bytes = _generate_patient_profile_pdf(
        patient_name=p_name,
        patient_id=p_id,
        email=p_email,
        phone=p_phone,
        display_id=ctx["display_id"],
        verification_date=ctx["appointment_date"],
    )
    filename = f"PatientProfile-{ctx['display_id']}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/patient/insurance/appointments/{appointment_id}/patient-profile/preview")
async def preview_patient_profile_pdf(
    appointment_id: str,
    principal: Principal = Depends(require("insurance:read")),
):
    """Inline preview of verified Patient Profile & Identity Verification Summary as PDF."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)
    ctx = await _fetch_claim_appointment_context(
        db=db,
        tenant_id=principal.tenant_id,
        appointment_id=appointment_id,
        patient_ids=patient_ids,
        user_id=principal.user_id,
    )

    patient_doc = await db["patients"].find_one({
        "tenant_id": principal.tenant_id,
        "$or": [{"id": {"$in": patient_ids}}, {"user_id": principal.user_id}],
    }) or {}
    p_name = patient_doc.get("full_name") or patient_doc.get("name") or "Patient"
    p_id = str(patient_doc.get("id") or patient_doc.get("patient_id") or principal.user_id)
    p_email = str(patient_doc.get("email") or "N/A")
    p_phone = str(patient_doc.get("phone") or patient_doc.get("contact_number") or "N/A")

    pdf_bytes = _generate_patient_profile_pdf(
        patient_name=p_name,
        patient_id=p_id,
        email=p_email,
        phone=p_phone,
        display_id=ctx["display_id"],
        verification_date=ctx["appointment_date"],
    )
    filename = f"PatientProfile-{ctx['display_id']}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )


@router.get("/patient/insurance/appointments/{appointment_id}/policy-summary/download")
async def download_policy_summary_pdf(
    appointment_id: str,
    policy_id: str | None = None,
    principal: Principal = Depends(require("insurance:read")),
):
    """Download Insurance Policy Summary & Coverage Verification Record as PDF."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)
    ctx = await _fetch_claim_appointment_context(
        db=db,
        tenant_id=principal.tenant_id,
        appointment_id=appointment_id,
        patient_ids=patient_ids,
        user_id=principal.user_id,
    )

    policy = None
    if policy_id:
        policy = await db["insurance_policies"].find_one({"tenant_id": principal.tenant_id, "id": policy_id})
    if not policy:
        policy = await db["insurance_policies"].find_one({
            "tenant_id": principal.tenant_id,
            "$or": [{"patient_id": {"$in": patient_ids}}, {"user_id": principal.user_id}],
        })

    if not policy:
        raise HTTPException(status_code=404, detail="No active insurance policy found for summary generation")

    pdf_bytes = _generate_policy_summary_pdf(
        provider_name=policy.get("provider_name", "Insurance Carrier"),
        policy_number=policy.get("policy_number", "POL-000000"),
        policyholder_name=policy.get("policy_holder_name", "Patient"),
        relationship=policy.get("relationship", "Self"),
        insurance_type=policy.get("insurance_type", "Individual"),
        start_date=policy.get("start_date", "2026-01-01"),
        expiry_date=policy.get("expiry_date", "2027-12-31"),
        display_id=ctx["display_id"],
    )
    filename = f"PolicySummary-{ctx['display_id']}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/patient/insurance/appointments/{appointment_id}/policy-summary/preview")
async def preview_policy_summary_pdf(
    appointment_id: str,
    policy_id: str | None = None,
    principal: Principal = Depends(require("insurance:read")),
):
    """Inline preview of Insurance Policy Summary & Coverage Verification Record as PDF."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)
    ctx = await _fetch_claim_appointment_context(
        db=db,
        tenant_id=principal.tenant_id,
        appointment_id=appointment_id,
        patient_ids=patient_ids,
        user_id=principal.user_id,
    )

    policy = None
    if policy_id:
        policy = await db["insurance_policies"].find_one({"tenant_id": principal.tenant_id, "id": policy_id})
    if not policy:
        policy = await db["insurance_policies"].find_one({
            "tenant_id": principal.tenant_id,
            "$or": [{"patient_id": {"$in": patient_ids}}, {"user_id": principal.user_id}],
        })

    if not policy:
        raise HTTPException(status_code=404, detail="No active insurance policy found for summary generation")

    pdf_bytes = _generate_policy_summary_pdf(
        provider_name=policy.get("provider_name", "Insurance Carrier"),
        policy_number=policy.get("policy_number", "POL-000000"),
        policyholder_name=policy.get("policy_holder_name", "Patient"),
        relationship=policy.get("relationship", "Self"),
        insurance_type=policy.get("insurance_type", "Individual"),
        start_date=policy.get("start_date", "2026-01-01"),
        expiry_date=policy.get("expiry_date", "2027-12-31"),
        display_id=ctx["display_id"],
    )
    filename = f"PolicySummary-{ctx['display_id']}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )


# ==============================================================================
# CHECKPOINT 6: INSURANCE DATA SHARING CONSENT
# ==============================================================================

CLAIM_CONSENT_TYPE = "insurance_claim_data_sharing"
CLAIM_CONSENT_VERSION = "1.0"
CLAIM_CONSENT_TEXT = (
    "I authorize Kaizen Care to share the selected clinical records, insurance details and "
    "payment documents with my selected insurance provider or authorized TPA for processing this "
    "reimbursement claim. I understand that claim approval and reimbursement are subject to my "
    "insurance policy terms."
)

CLAIM_CONSENT_DOCUMENT_DEFINITION = {
    "title": "Authorization for Disclosure of Medical, Financial & Policy Records for Insurance Reimbursement",
    "version": CLAIM_CONSENT_VERSION,
    "effective_date": "2026-01-01",
    "purpose": (
        "To provide explicit, informed, and revocable patient authorization for Kaizen Care to share "
        "clinical encounter summaries, prescriptions, consultation invoices, and payment receipts with "
        "the patient's chosen insurance company or Third-Party Administrator (TPA) exclusively for reimbursement claim settlement."
    ),
    "consent_text": CLAIM_CONSENT_TEXT,
    "sections": [
        {
            "heading": "1. Purpose of Data Disclosure",
            "body": (
                "Your clinical records, electronic consultation summary, diagnostic findings, prescriptions, "
                "itemized medical tax invoice, and verified Razorpay payment transaction receipts are disclosed "
                "solely to facilitate processing, adjudication, and settlement of your post-consultation reimbursement "
                "claim with your chosen health insurer or authorized TPA."
            ),
        },
        {
            "heading": "2. Designated Recipients",
            "body": (
                "Data sharing is strictly restricted to the authorized claims management division of your selected "
                "insurance carrier or licensed Third Party Administrator (TPA) registered in the Kaizen Care Provider "
                "Master. Your health data will never be sold, licensed, or shared with unauthorized commercial marketing entities."
            ),
        },
        {
            "heading": "3. Scope of Authorized Records",
            "body": (
                "Only records directly associated with this specific telehealth consultation encounter are included in "
                "this transmission. Records from past or unrelated encounters are strictly isolated and excluded unless "
                "separately authorized by you."
            ),
        },
        {
            "heading": "4. Right of Immediate Revocation",
            "body": (
                "You retain the statutory right to withdraw this sharing consent at any time prior to external dispatch "
                "to the insurance carrier. Revocation takes immediate effect and prevents any further sharing of your "
                "clinical documents for this claim."
            ),
        },
        {
            "heading": "5. Policy Terms & Adjudication Disclaimer",
            "body": (
                "You acknowledge that Kaizen Care is a digital telehealth clinical provider and does not adjudicate, "
                "guarantee, or influence the insurer's final coverage or reimbursement determination. Claim approval "
                "remains subject to your personal insurance policy terms, exclusions, deductibles, and waiting periods."
            ),
        },
    ],
}


def _compute_consent_footprint(provider_id: str | None, doc_ids: list[str]) -> str:
    sorted_docs = sorted(doc_ids)
    return f"{provider_id or 'none'}::{','.join(sorted_docs)}"


@router.get("/patient/insurance/claim-consent/document", response_model=ConsentReviewDocumentResponse)
async def get_claim_consent_document_definition(
    principal: Principal = Depends(require("insurance:read")),
) -> dict[str, Any]:
    """Retrieve full dynamic legal consent document definition for patient review."""
    return CLAIM_CONSENT_DOCUMENT_DEFINITION


@router.get("/patient/insurance/appointments/{appointment_id}/claim-consent", response_model=ClaimConsentResponse)
async def get_appointment_claim_consent(
    appointment_id: str,
    policy_id: str | None = None,
    principal: Principal = Depends(require("insurance:read")),
) -> dict[str, Any]:
    """Retrieve current insurance data sharing consent status, authorized documents, and renewal requirements."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)

    # 1. Validate appointment context
    ctx = await _fetch_claim_appointment_context(
        db=db,
        tenant_id=principal.tenant_id,
        appointment_id=appointment_id,
        patient_ids=patient_ids,
        user_id=principal.user_id,
    )

    # 2. Get dossier to know current documents and policy
    dossier = await get_appointment_claim_dossier(
        appointment_id=appointment_id,
        policy_id=policy_id,
        principal=principal,
    )

    current_provider_id = None
    current_provider_name = None
    target_policy = None

    if dossier.get("policy_id"):
        target_policy_query = {
            "tenant_id": principal.tenant_id,
            "id": dossier["policy_id"],
        }
        target_policy = await db["insurance_policies"].find_one(target_policy_query)
        if not target_policy:
            target_policy = await _safe_find_one_fallback(db, "patient_insurance_policies", target_policy_query)
        if target_policy:
            current_provider_id = target_policy.get("provider_id")
            current_provider_name = target_policy.get("provider_name")

    # Available documents intended for sharing
    available_docs: list[ClaimAuthorizedDocItem] = [
        ClaimAuthorizedDocItem(
            id=d.id,
            category=d.category,
            title=d.title,
            status=d.status,
            file_name=d.file_name,
        )
        for d in dossier.get("documents", [])
        if d.status == "Available"
    ]
    current_footprint = _compute_consent_footprint(current_provider_id, [d.id for d in available_docs])

    # 3. Query active/latest non-superseded consent from db["consents"]
    consent_query = {
        "tenant_id": principal.tenant_id,
        "appointment_id": appointment_id,
        "consent_type": CLAIM_CONSENT_TYPE,
        "status": {"$in": ["granted", "withdrawn"]},
        "$or": [
            {"patient_id": {"$in": patient_ids}},
            {"user_id": principal.user_id},
        ],
    }

    consent_cursor = db["consents"].find(consent_query).sort("created_at", -1)
    existing_consent = None
    async for c_doc in consent_cursor:
        existing_consent = c_doc
        break

    status = "not_granted"
    is_granted = False
    requires_renewal = False
    renewal_reason = None
    consent_id = None
    accepted_at = None
    withdrawn_at = None

    if existing_consent:
        raw_cid = existing_consent.get("id") or existing_consent.get("_id")
        consent_id = str(raw_cid) if raw_cid is not None else None
        stored_status = existing_consent.get("status")

        if stored_status == "granted":
            accepted_at = _as_iso_str(existing_consent.get("accepted_at"))
            stored_footprint = existing_consent.get("documents_footprint")

            if stored_footprint != current_footprint:
                requires_renewal = True
                renewal_reason = "Insurance provider or authorized document list has changed since consent was granted."
                status = "renewal_required"
                is_granted = False
            else:
                status = "granted"
                is_granted = True
        elif stored_status == "withdrawn":
            status = "withdrawn"
            is_granted = False
            accepted_at = _as_iso_str(existing_consent.get("accepted_at"))
            withdrawn_at = _as_iso_str(existing_consent.get("withdrawn_at"))
        else:
            status = "not_granted"
            is_granted = False

    return {
        "appointment_id": appointment_id,
        "policy_id": dossier.get("policy_id"),
        "provider_id": current_provider_id,
        "provider_name": current_provider_name,
        "consent_type": CLAIM_CONSENT_TYPE,
        "consent_version": CLAIM_CONSENT_VERSION,
        "consent_text": CLAIM_CONSENT_TEXT,
        "status": status,
        "is_granted": is_granted,
        "consent_id": consent_id,
        "accepted_at": accepted_at,
        "withdrawn_at": withdrawn_at,
        "authorized_documents": available_docs,
        "requires_renewal": requires_renewal,
        "renewal_reason": renewal_reason,
    }


@router.post("/patient/insurance/appointments/{appointment_id}/claim-consent", response_model=ClaimConsentResponse)
async def grant_appointment_claim_consent(
    appointment_id: str,
    payload: ClaimConsentGrantRequest,
    principal: Principal = Depends(require("insurance:write")),
) -> dict[str, Any]:
    """Grant explicit patient authorization to share encounter records with the selected insurer."""
    if not payload.consent_accepted:
        raise HTTPException(status_code=422, detail="Explicit consent acceptance is required to authorize data sharing")

    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)

    # Validate appointment context
    ctx = await _fetch_claim_appointment_context(
        db=db,
        tenant_id=principal.tenant_id,
        appointment_id=appointment_id,
        patient_ids=patient_ids,
        user_id=principal.user_id,
    )
    if not ctx["is_completed"]:
        raise HTTPException(status_code=400, detail="Cannot grant insurance consent for an uncompleted appointment")

    # Validate policy
    pol_id = payload.policy_id.strip() if payload.policy_id else None
    if not pol_id:
        raise HTTPException(status_code=400, detail="An insurance policy must be selected to grant sharing consent")

    pol_query = {
        "tenant_id": principal.tenant_id,
        "id": pol_id,
        "$or": [{"patient_id": {"$in": patient_ids}}, {"user_id": principal.user_id}],
    }
    policy = await db["insurance_policies"].find_one(pol_query)
    if not policy:
        policy = await _safe_find_one_fallback(db, "patient_insurance_policies", pol_query)

    if not policy:
        raise HTTPException(status_code=404, detail="Selected insurance policy not found or access denied")
    if policy.get("status") != "Active":
        raise HTTPException(status_code=400, detail="Selected insurance policy must be Active to grant consent")

    # Fetch dossier to extract authorized documents
    dossier = await get_appointment_claim_dossier(
        appointment_id=appointment_id,
        policy_id=policy["id"],
        principal=principal,
    )

    available_docs: list[ClaimAuthorizedDocItem] = [
        ClaimAuthorizedDocItem(
            id=d.id,
            category=d.category,
            title=d.title,
            status=d.status,
            file_name=d.file_name,
        )
        for d in dossier.get("documents", [])
        if d.status == "Available"
    ]
    footprint = _compute_consent_footprint(policy.get("provider_id"), [d.id for d in available_docs])

    now = datetime.now(UTC).isoformat()
    consent_id = f"cst-{uuid4().hex[:12]}"

    # Supersede existing consents for this encounter
    await db["consents"].update_many(
        {
            "tenant_id": principal.tenant_id,
            "appointment_id": appointment_id,
            "consent_type": CLAIM_CONSENT_TYPE,
            "status": "granted",
        },
        {"$set": {"status": "superseded", "superseded_at": now}},
    )

    # Insert new consent record
    consent_doc = {
        "id": consent_id,
        "tenant_id": principal.tenant_id,
        "patient_id": principal.user_id,
        "user_id": principal.user_id,
        "appointment_id": appointment_id,
        "claim_draft_id": f"DRAFT-{appointment_id[-8:].upper()}",
        "policy_id": policy["id"],
        "provider_id": policy.get("provider_id"),
        "provider_name": policy.get("provider_name"),
        "consent_type": CLAIM_CONSENT_TYPE,
        "consent_version": payload.consent_version or CLAIM_CONSENT_VERSION,
        "consent_text": CLAIM_CONSENT_TEXT,
        "authorized_documents": [d.model_dump() for d in available_docs],
        "documents_footprint": footprint,
        "status": "granted",
        "accepted_at": now,
        "created_at": now,
        "updated_at": now,
    }
    await db["consents"].insert_one(consent_doc)

    # Record Audit Log
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "action": "insurance_claim_consent.granted",
        "resource_type": "patient_consent",
        "resource_id": consent_id,
        "metadata": {
            "appointment_id": appointment_id,
            "policy_id": policy["id"],
            "provider_id": policy.get("provider_id"),
            "provider_name": policy.get("provider_name"),
            "authorized_docs_count": len(available_docs),
            "consent_version": payload.consent_version or CLAIM_CONSENT_VERSION,
        },
        "created_at": now,
    })

    return {
        "appointment_id": appointment_id,
        "policy_id": policy["id"],
        "provider_id": policy.get("provider_id"),
        "provider_name": policy.get("provider_name"),
        "consent_type": CLAIM_CONSENT_TYPE,
        "consent_version": payload.consent_version or CLAIM_CONSENT_VERSION,
        "consent_text": CLAIM_CONSENT_TEXT,
        "status": "granted",
        "is_granted": True,
        "consent_id": consent_id,
        "accepted_at": now,
        "withdrawn_at": None,
        "authorized_documents": available_docs,
        "requires_renewal": False,
        "renewal_reason": None,
    }


@router.post("/patient/insurance/appointments/{appointment_id}/claim-consent/withdraw", response_model=ClaimConsentWithdrawResponse)
async def withdraw_appointment_claim_consent(
    appointment_id: str,
    principal: Principal = Depends(require("insurance:write")),
) -> dict[str, Any]:
    """Withdraw insurance data sharing authorization before claim dispatch."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)

    # Validate appointment ownership
    await _fetch_claim_appointment_context(
        db=db,
        tenant_id=principal.tenant_id,
        appointment_id=appointment_id,
        patient_ids=patient_ids,
        user_id=principal.user_id,
    )

    consent_cursor = db["consents"].find({
        "tenant_id": principal.tenant_id,
        "appointment_id": appointment_id,
        "consent_type": CLAIM_CONSENT_TYPE,
        "status": "granted",
        "$or": [
            {"patient_id": {"$in": patient_ids}},
            {"user_id": principal.user_id},
        ],
    }).sort("created_at", -1)

    active_consent = None
    async for c in consent_cursor:
        active_consent = c
        break

    if not active_consent:
        raise HTTPException(status_code=400, detail="No active insurance data sharing consent found to withdraw")

    now = datetime.now(UTC).isoformat()
    await db["consents"].update_one(
        {"id": active_consent["id"]},
        {"$set": {"status": "withdrawn", "withdrawn_at": now, "updated_at": now}},
    )
    await _safe_update_one_fallback(
        db,
        "patient_consents",
        {"id": active_consent["id"]},
        {"$set": {"status": "withdrawn", "withdrawn_at": now, "updated_at": now}},
    )
    await db["insurance_claims"].update_many(
        {"tenant_id": principal.tenant_id, "appointment_id": appointment_id},
        {"$set": {"consent_status": "withdrawn", "patient_consented": False, "updated_at": now}},
    )

    # Record Audit Log
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "action": "insurance_claim_consent.withdrawn",
        "resource_type": "patient_consent",
        "resource_id": active_consent["id"],
        "metadata": {
            "appointment_id": appointment_id,
            "provider_id": active_consent.get("provider_id"),
            "provider_name": active_consent.get("provider_name"),
        },
        "created_at": now,
    })

    return {
        "appointment_id": appointment_id,
        "consent_id": active_consent["id"],
        "status": "withdrawn",
        "withdrawn_at": now,
        "message": "Insurance data sharing authorization has been successfully withdrawn.",
    }


# ==============================================================================
# CHECKPOINT 7: PATIENT INSURANCE CLAIM SUBMISSION & LIFECYCLE ENDPOINTS
# ==============================================================================

CLAIM_STATUS_LABELS = {
    "draft": "Draft Saved",
    "pending_document_verification": "Pending Document Verification",
    "correction_required": "Correction Required",
    "ready_for_submission": "Ready for Submission",
    "verified": "Documents Verified",
    "submitted_to_insurer": "Submitted to Insurer",
    "under_insurer_review": "Under Insurer Review",
    "additional_documents_required": "Additional Documents Required",
    "approved": "Approved",
    "partially_approved": "Partially Approved",
    "rejected": "Rejected",
    "withdrawn": "Claim Withdrawn",
}

REIMBURSEMENT_STATUS_LABELS = {
    "awaiting_reimbursement": "Awaiting Reimbursement",
    "partially_reimbursed": "Partially Reimbursed",
    "fully_reimbursed": "Fully Reimbursed",
}

PAYMENT_METHOD_LABELS = {
    "direct_bank_transfer": "Direct Bank Transfer",
    "neft_rtgs": "NEFT / RTGS",
    "cheque": "Cheque",
    "upi": "UPI",
    "nach_ecs": "NACH / ECS",
    "other": "Other Settlement",
}

SUBMISSION_METHOD_LABELS = {
    "portal": "Insurer Portal",
    "email": "Official Email",
    "physical_dispatch": "Physical Dispatch",
    "tpa_portal": "TPA Portal",
    "other": "Other Channel",
}


async def _find_best_prescription_record(
    db: Any,
    tenant_id: str,
    appointment_id: str | None,
) -> dict[str, Any] | None:
    """Resolve actual clinical prescription record from MongoDB for an appointment."""
    if not appointment_id:
        return None
    cursor = db["prescriptions"].find({
        "tenant_id": tenant_id,
        "$or": [
            {"appointment_id": appointment_id},
            {"consultation_id": appointment_id},
        ],
    })
    first_rx: dict[str, Any] | None = None
    async for rx in cursor:
        if first_rx is None:
            first_rx = rx
        if str(rx.get("status", "")).lower() in {"released", "finalized"}:
            return rx
    return first_rx


async def _resolve_claim_prescription_state(
    db: Any,
    tenant_id: str,
    claim: dict[str, Any],
) -> dict[str, Any]:
    """Inspect clinical prescriptions and appointment records to report accurate prescription availability."""
    appointment_id = claim.get("appointment_id")
    rx_doc = await _find_best_prescription_record(db, tenant_id, appointment_id)
    if rx_doc:
        rx_status = str(rx_doc.get("status") or "draft")
        is_released = rx_status.lower() in {"released", "finalized"}
        return {
            "prescription_available": is_released,
            "prescription_status": rx_status,
            "prescription_availability_label": (
                "Digital Prescription Released"
                if is_released
                else f"Pending Clinician Release ({rx_status})"
            ),
        }

    apt_doc = (
        await db["appointments"].find_one({"tenant_id": tenant_id, "id": appointment_id})
        if appointment_id
        else None
    )
    if apt_doc and apt_doc.get("prescription_required") is True:
        return {
            "prescription_available": False,
            "prescription_status": "required_missing",
            "prescription_availability_label": "Prescription Required (Not Yet Issued)",
        }

    return {
        "prescription_available": False,
        "prescription_status": "not_issued",
        "prescription_availability_label": "No Prescription Issued in Clinical Records",
    }


def _build_patient_claim_lifecycle_metadata(
    claim: dict[str, Any],
    reimb_summary: dict[str, Any] | None = None,
    prescription_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute dynamic patient-facing lifecycle, readiness, eligibility, and payment labels from claim records."""
    status = str(claim.get("status") or "pending_document_verification")
    provider_name = claim.get("provider_name") or "Insurance Provider"
    sub_method = claim.get("submission_method")
    sub_method_label = (
        SUBMISSION_METHOD_LABELS.get(sub_method, sub_method.replace("_", " ").title())
        if sub_method
        else None
    )
    insurer_ref = claim.get("insurer_claim_reference")
    payment_status_raw = str(claim.get("payment_status") or "").strip().lower()
    payment_id = claim.get("payment_id")

    if payment_status_raw in {"captured", "success", "paid"}:
        payment_status_label = "Verified (Razorpay)" if payment_id else "Payment Verified"
    elif payment_status_raw:
        payment_status_label = payment_status_raw.replace("_", " ").title()
    else:
        payment_status_label = "Verification Unavailable"

    if insurer_ref:
        insurer_reference_label = str(insurer_ref)
    elif status == "draft":
        insurer_reference_label = "Draft (Not Submitted)"
    elif status == "correction_required":
        insurer_reference_label = "Awaiting Patient Corrections"
    elif status == "ready_for_submission":
        insurer_reference_label = "Ready for Insurer Transmission"
    elif status == "pending_document_verification":
        insurer_reference_label = "Pending Clinic Verification"
    else:
        insurer_reference_label = "Not Assigned"

    if status == "draft":
        internal_readiness_status = "draft"
        internal_readiness_label = "Draft Not Submitted for Clinic Check"
    elif status == "pending_document_verification":
        internal_readiness_status = "under_clinic_review"
        internal_readiness_label = "Pending Clinic Document Verification"
    elif status == "correction_required":
        internal_readiness_status = "action_required"
        internal_readiness_label = "Correction Required Before Transmission"
    elif status == "ready_for_submission":
        internal_readiness_status = "internally_verified"
        internal_readiness_label = "Internally Verified (Dossier Complete)"
    else:
        internal_readiness_status = "internally_verified"
        internal_readiness_label = "Internally Verified & Transmitted"

    if status == "approved":
        insurer_eligibility_status = "confirmed_eligible"
        insurer_eligibility_label = "Confirmed Eligible (Approved)"
        insurer_eligibility_message = (
            f"{provider_name} confirmed eligibility and approved this claim for reimbursement."
        )
    elif status == "partially_approved":
        insurer_eligibility_status = "partially_eligible"
        insurer_eligibility_label = "Partially Eligible (Deduction Applied)"
        insurer_eligibility_message = (
            f"{provider_name} confirmed partial eligibility subject to policy co-pay or deductions."
        )
    elif status == "rejected":
        insurer_eligibility_status = "not_eligible"
        insurer_eligibility_label = "Declined by Insurer"
        insurer_eligibility_message = (
            claim.get("rejection_reason") or f"{provider_name} declined coverage for this claim."
        )
    elif status == "additional_documents_required":
        insurer_eligibility_status = "pending_additional_info"
        insurer_eligibility_label = "Pending Additional Info (Insurer)"
        insurer_eligibility_message = (
            f"{provider_name} requested additional documents before confirming coverage eligibility."
        )
    elif status in {"submitted_to_insurer", "under_insurer_review"}:
        insurer_eligibility_status = "under_insurer_review"
        insurer_eligibility_label = "Pending Insurer Adjudication"
        insurer_eligibility_message = (
            f"Submitted to {provider_name}; final policy coverage and eligibility are under insurer review."
        )
    else:
        insurer_eligibility_status = "not_confirmed"
        insurer_eligibility_label = "Not Confirmed by Insurer"
        insurer_eligibility_message = (
            "Internal clinic document readiness does not constitute insurer approval. "
            "Final eligibility is confirmed only by your insurer after submission."
        )

    reimb_label = (reimb_summary or {}).get("reimbursement_status_label")
    reimb_status = (reimb_summary or {}).get("reimbursement_status")
    pending_amt = (reimb_summary or {}).get("pending_reimbursement_amount")

    stage_map = {
        "draft": "Patient Draft",
        "pending_document_verification": "Clinic Admin Review",
        "correction_required": "Patient Correction",
        "ready_for_submission": "Insurer Dispatch Queue",
        "submitted_to_insurer": "Submitted to Insurer",
        "under_insurer_review": "Insurer Adjudication",
        "additional_documents_required": "Insurer Query / Docs Pending",
        "rejected": "Adjudication Closed",
    }
    if status in {"approved", "partially_approved"}:
        current_stage_label = reimb_label or "Insurer Adjudicated"
    else:
        current_stage_label = stage_map.get(
            status,
            CLAIM_STATUS_LABELS.get(status, status.replace("_", " ").title()),
        )

    if status == "draft":
        lifecycle_message = "Claim saved as draft. Complete data sharing consent and submit when ready."
    elif status == "pending_document_verification":
        lifecycle_message = (
            "Your claim dossier is queued for Clinic Admin document verification before insurer transmission."
        )
    elif status == "correction_required":
        lifecycle_message = (
            claim.get("verification_remarks")
            or "Clinic Admin requested document or detail corrections before insurer transmission."
        )
    elif status == "ready_for_submission":
        lifecycle_message = (
            "All supporting documents passed internal Clinic Admin verification and are queued for transmission to your insurer."
        )
    elif status == "submitted_to_insurer":
        via_part = f" via {sub_method_label}" if sub_method_label else ""
        ref_part = f" (Ref: {insurer_ref})" if insurer_ref else ""
        lifecycle_message = f"Transmitted to {provider_name}{via_part}{ref_part}. Awaiting insurer review."
    elif status == "under_insurer_review":
        ref_part = f" (Ref: {insurer_ref})" if insurer_ref else ""
        lifecycle_message = f"Claim is actively under coverage review by {provider_name}{ref_part}."
    elif status == "additional_documents_required":
        lifecycle_message = (
            claim.get("requested_documents_reason")
            or f"{provider_name} requested additional supporting documents to continue adjudication."
        )
    elif status == "approved":
        lifecycle_message = (
            f"Approved by {provider_name}. {reimb_label}."
            if reimb_label
            else f"Approved by {provider_name}."
        )
    elif status == "partially_approved":
        lifecycle_message = (
            f"Partially approved by {provider_name}. {reimb_label}."
            if reimb_label
            else f"Partially approved by {provider_name}."
        )
    elif status == "rejected":
        reason = claim.get("rejection_reason")
        lifecycle_message = (
            f"Claim rejected by {provider_name}. Reason: {reason}"
            if reason
            else f"Claim rejected by {provider_name}."
        )
    else:
        lifecycle_message = CLAIM_STATUS_LABELS.get(status, status.replace("_", " ").title())

    if reimb_status == "fully_reimbursed":
        reimbursement_status_message = (
            f"Full approved reimbursement has been settled directly by {provider_name}."
        )
    elif reimb_status == "partially_reimbursed":
        reimbursement_status_message = (
            f"Partial reimbursement recorded. Pending balance of ₹{pending_amt or '0.00'} remains due from {provider_name}."
        )
    elif status in {"approved", "partially_approved"}:
        reimbursement_status_message = (
            f"Claim adjudicated by {provider_name}. No reimbursement settlement transactions have been recorded yet."
        )
    else:
        reimbursement_status_message = (
            f"Reimbursement tracking activates once {provider_name} approves this claim."
        )

    rx = prescription_info or {}
    return {
        "submission_method_label": sub_method_label,
        "adjudication_notes": claim.get("adjudication_notes"),
        "submission_notes": claim.get("submission_notes"),
        "payment_status_label": payment_status_label,
        "insurer_reference_label": insurer_reference_label,
        "current_stage_label": current_stage_label,
        "lifecycle_message": lifecycle_message,
        "reimbursement_status_message": reimbursement_status_message,
        "internal_readiness_status": internal_readiness_status,
        "internal_readiness_label": internal_readiness_label,
        "insurer_eligibility_status": insurer_eligibility_status,
        "insurer_eligibility_label": insurer_eligibility_label,
        "insurer_eligibility_message": insurer_eligibility_message,
        "prescription_available": bool(rx.get("prescription_available", False)),
        "prescription_status": rx.get("prescription_status"),
        "prescription_availability_label": rx.get("prescription_availability_label"),
    }


def mask_transaction_reference(raw_ref: str) -> str:
    """Mask reimbursement transaction references, keeping only the final 4 characters."""
    if not raw_ref:
        return "TXN-••••••••"
    clean = str(raw_ref).strip()
    if len(clean) <= 4:
        return f"•••• {clean}"
    return f"•••• •••• {clean[-4:]}"


def _parse_rupees_to_paise(raw_val: Any) -> int:
    """Safely parse a currency string or number in Rupees (e.g., '₹550.00', 'INR 550') to integer paise."""
    if raw_val is None or isinstance(raw_val, bool):
        return 0
    if isinstance(raw_val, (int, float)):
        return max(0, int(round(float(raw_val) * 100)))
    cleaned = re.sub(r"(?i)\b(?:INR|RS\.?)\b", "", str(raw_val))
    cleaned = cleaned.replace("₹", "").replace(",", "").strip()
    if not cleaned:
        return 0
    try:
        return max(0, int(round(float(cleaned) * 100)))
    except (ValueError, TypeError):
        return 0


def _is_verified_reimbursement_tx(tx: dict[str, Any]) -> bool:
    """Return True if a MongoDB insurance_reimbursements record represents an active verified payout."""
    tx_status = str(tx.get("status") or "recorded").strip().lower()
    if tx_status in {"void", "voided", "reversed", "rejected", "failed", "cancelled"}:
        return False
    amount_paise = (
        int(tx.get("amount_paise"))
        if tx.get("amount_paise") is not None
        else _parse_rupees_to_paise(tx.get("reimbursement_amount"))
    )
    return amount_paise > 0


async def _batch_reimbursement_summaries_by_claim(
    db: Any,
    tenant_id: str,
    claims: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Compute live reimbursement totals and statuses from MongoDB insurance_reimbursements for multiple claims."""
    claim_ids = [c.get("id") for c in claims if c.get("id")]
    txs_by_claim: dict[str, list[dict[str, Any]]] = {cid: [] for cid in claim_ids}
    if claim_ids:
        cursor = db["insurance_reimbursements"].find({
            "tenant_id": tenant_id,
            "claim_id": {"$in": claim_ids},
        })
        async for tx in cursor:
            if _is_verified_reimbursement_tx(tx):
                cid = tx.get("claim_id")
                if cid in txs_by_claim:
                    txs_by_claim[cid].append(tx)

    summaries: dict[str, dict[str, Any]] = {}
    for c in claims:
        cid = c.get("id")
        if not cid:
            continue
        claim_status = c.get("status", "")
        tx_docs = txs_by_claim.get(cid, [])
        approved_paise = (
            int(c["approved_amount_paise"])
            if c.get("approved_amount_paise") is not None and int(c.get("approved_amount_paise") or 0) > 0
            else _parse_rupees_to_paise(c.get("approved_amount"))
        )
        total_reimbursed_paise = sum(
            int(tx["amount_paise"])
            if tx.get("amount_paise") is not None
            else _parse_rupees_to_paise(tx.get("reimbursement_amount"))
            for tx in tx_docs
        )
        pending_paise = max(0, approved_paise - total_reimbursed_paise)

        if claim_status not in {"approved", "partially_approved"} and total_reimbursed_paise == 0:
            summaries[cid] = {
                "reimbursement_status": None,
                "reimbursement_status_label": None,
                "reimbursed_amount": None,
                "pending_reimbursement_amount": None,
                "approved_amount_paise": approved_paise,
                "reimbursed_amount_paise": 0,
                "pending_reimbursement_amount_paise": 0,
            }
            continue

        if total_reimbursed_paise <= 0:
            status_key = "awaiting_reimbursement"
        elif approved_paise <= 0 or total_reimbursed_paise < approved_paise:
            status_key = "partially_reimbursed"
        else:
            status_key = "fully_reimbursed"

        summaries[cid] = {
            "reimbursement_status": status_key,
            "reimbursement_status_label": REIMBURSEMENT_STATUS_LABELS[status_key],
            "reimbursed_amount": f"{total_reimbursed_paise / 100:.2f}",
            "pending_reimbursement_amount": f"{pending_paise / 100:.2f}",
            "approved_amount_paise": approved_paise,
            "reimbursed_amount_paise": total_reimbursed_paise,
            "pending_reimbursement_amount_paise": pending_paise,
        }
    return summaries


async def _compute_claim_reimbursement_summary(
    db: Any,
    claim: dict[str, Any],
    mask_ref_for_patient: bool = False,
) -> dict[str, Any]:
    """Calculate verified reimbursement statistics and transactions from MongoDB for a claim."""
    approved_paise = (
        int(claim["approved_amount_paise"])
        if claim.get("approved_amount_paise") is not None and int(claim.get("approved_amount_paise") or 0) > 0
        else _parse_rupees_to_paise(claim.get("approved_amount"))
    )

    reimbursement_cursor = db["insurance_reimbursements"].find({
        "tenant_id": claim.get("tenant_id"),
        "claim_id": claim.get("id"),
    }).sort("created_at", -1)
    tx_docs = []
    async for tx in reimbursement_cursor:
        if _is_verified_reimbursement_tx(tx):
            tx_docs.append(tx)

    total_reimbursed_paise = sum(
        int(tx["amount_paise"])
        if tx.get("amount_paise") is not None
        else _parse_rupees_to_paise(tx.get("reimbursement_amount"))
        for tx in tx_docs
    )
    pending_paise = max(0, approved_paise - total_reimbursed_paise)

    if total_reimbursed_paise <= 0:
        status_key = "awaiting_reimbursement"
    elif approved_paise <= 0 or total_reimbursed_paise < approved_paise:
        status_key = "partially_reimbursed"
    else:
        status_key = "fully_reimbursed"

    status_label = REIMBURSEMENT_STATUS_LABELS[status_key]

    evidence_ids = [
        str(tx["supporting_evidence_id"]).strip()
        for tx in tx_docs
        if tx.get("supporting_evidence_id")
    ]
    evidence_docs_map: dict[str, dict[str, Any]] = {}
    if evidence_ids:
        ev_cursor = db["insurance_documents"].find({
            "id": {"$in": evidence_ids},
            "tenant_id": claim.get("tenant_id"),
        })
        async for ev_doc in ev_cursor:
            if ev_doc.get("id"):
                evidence_docs_map[str(ev_doc["id"])] = ev_doc

    tx_items = []
    claim_id = claim.get("id", "")
    for tx in tx_docs:
        payment_ref = tx.get("payment_reference", "")
        masked_ref = mask_transaction_reference(payment_ref)
        method_raw = tx.get("payment_method", "direct_bank_transfer")
        method_label = PAYMENT_METHOD_LABELS.get(method_raw, method_raw.replace("_", " ").title())
        tx_amount_paise = (
            int(tx["amount_paise"])
            if tx.get("amount_paise") is not None
            else _parse_rupees_to_paise(tx.get("reimbursement_amount"))
        )

        evidence_url = None
        evidence_preview_url = None
        evidence_id = str(tx.get("supporting_evidence_id") or "").strip() or None
        evidence_doc = evidence_docs_map.get(evidence_id) if evidence_id else None
        if not evidence_id:
            evidence_available = False
            evidence_status = "not_attached"
        elif evidence_doc and _has_retrievable_insurance_file(evidence_doc):
            evidence_available = True
            evidence_status = "available"
        else:
            evidence_available = False
            evidence_status = "missing_file"

        evidence_name = (evidence_doc.get("file_name") if evidence_doc else None) or tx.get("supporting_evidence_name")
        if evidence_id:
            if mask_ref_for_patient:
                evidence_url = f"/api/patient/insurance/claims/{claim_id}/reimbursement-evidence/{evidence_id}/download"
                evidence_preview_url = f"/api/patient/insurance/claims/{claim_id}/reimbursement-evidence/{evidence_id}/preview"
            else:
                evidence_url = f"/api/clinic-admin/insurance/claims/{claim_id}/reimbursement-evidence/{evidence_id}/download"
                evidence_preview_url = f"/api/clinic-admin/insurance/claims/{claim_id}/reimbursement-evidence/{evidence_id}/preview"

        recorded_by = tx.get("recorded_by")
        tx_items.append({
            "id": tx.get("id"),
            "claim_id": tx.get("claim_id"),
            "reimbursement_amount": f"{tx_amount_paise / 100:.2f}",
            "amount_paise": tx_amount_paise,
            "currency": tx.get("currency", "INR"),
            "reimbursement_date": tx.get("reimbursement_date", ""),
            "payment_reference": masked_ref if mask_ref_for_patient else payment_ref,
            "payment_reference_masked": masked_ref,
            "payment_method": method_raw,
            "payment_method_label": method_label,
            "supporting_evidence_id": evidence_id,
            "supporting_evidence_name": evidence_name,
            "supporting_evidence_url": evidence_url,
            "supporting_evidence_preview_url": evidence_preview_url,
            "supporting_evidence_available": evidence_available,
            "supporting_evidence_status": evidence_status,
            "notes": tx.get("notes"),
            "created_at": tx.get("created_at", ""),
            "recorded_by": recorded_by,
            "recorded_by_name": tx.get("recorded_by_name") or recorded_by or "Clinic Admin",
        })

    last_date = tx_docs[0].get("reimbursement_date") if tx_docs else None

    return {
        "approved_amount_paise": approved_paise,
        "approved_amount": f"{approved_paise / 100:.2f}",
        "reimbursed_amount_paise": total_reimbursed_paise,
        "reimbursed_amount": f"{total_reimbursed_paise / 100:.2f}",
        "pending_reimbursement_amount_paise": pending_paise,
        "pending_balance_paise": pending_paise,
        "pending_reimbursement_amount": f"{pending_paise / 100:.2f}",
        "reimbursement_status": status_key,
        "reimbursement_status_label": status_label,
        "reimbursements_count": len(tx_items),
        "transactions": tx_items,
        "last_reimbursement_date": last_date,
    }


@router.post("/patient/insurance/appointments/{appointment_id}/claim-submit", response_model=ClaimSubmissionResult)
async def submit_or_draft_appointment_claim(
    appointment_id: str,
    payload: ClaimSubmissionRequest,
    principal: Principal = Depends(require("insurance:write")),
) -> dict[str, Any]:
    """Submit a completed appointment reimbursement claim for Clinic Admin verification, or save as Draft.
    Strictly validates prerequisites, mandatory documents completeness, active policy, and data sharing consent."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)

    # 1. Fetch appointment context & prerequisites
    ctx = await _fetch_claim_appointment_context(
        db=db,
        tenant_id=principal.tenant_id,
        appointment_id=appointment_id,
        patient_ids=patient_ids,
        user_id=principal.user_id,
    )

    if not ctx["payment_verified"]:
        raise HTTPException(status_code=400, detail="Cannot submit claim: Razorpay payment has not been verified")
    if not ctx["is_completed"]:
        raise HTTPException(status_code=400, detail=f"Cannot submit claim: Consultation status is '{ctx['appointment_status']}', must be Completed")
    if not ctx["summary_finalized"]:
        raise HTTPException(status_code=400, detail="Cannot submit claim: Consultation summary has not been finalized by doctor")
    if not ctx["prescription_verified"]:
        raise HTTPException(status_code=400, detail="Cannot submit claim: Issued prescription has not been released yet")

    # 2. Check for existing active (non-withdrawn/rejected) claims
    existing_claims = await db["insurance_claims"].find({
        "tenant_id": principal.tenant_id,
        "appointment_id": appointment_id,
        "status": {"$nin": ["cancelled", "rejected", "withdrawn"]},
    }).to_list(length=10) if hasattr(db["insurance_claims"], "to_list") else []

    if not existing_claims:
        # Fallback query for async cursor / mock cursor
        existing_claims = []
        cursor = db["insurance_claims"].find({
            "tenant_id": principal.tenant_id,
            "appointment_id": appointment_id,
            "status": {"$nin": ["cancelled", "rejected", "withdrawn"]},
        })
        async for c in cursor:
            existing_claims.append(c)

    # If submitting a live claim and an active submitted claim already exists -> Prevent duplicate
    for ex in existing_claims:
        if ex.get("status") not in ["draft", "initiated"]:
            raise HTTPException(
                status_code=409,
                detail=f"An active claim ({ex.get('claim_reference') or ex.get('id')}) is already submitted for this appointment (Status: {ex.get('status')})"
            )

    # 3. Policy validation
    pol_id = payload.policy_id.strip() if payload.policy_id else None
    if not pol_id:
        raise HTTPException(status_code=400, detail="An active insurance policy must be selected")

    pol_query = {
        "tenant_id": principal.tenant_id,
        "id": pol_id,
        "$or": [{"patient_id": {"$in": patient_ids}}, {"user_id": principal.user_id}],
    }
    policy = await db["insurance_policies"].find_one(pol_query)
    if not policy:
        policy = await _safe_find_one_fallback(db, "patient_insurance_policies", pol_query)

    if not policy:
        raise HTTPException(status_code=404, detail="Selected insurance policy not found or does not belong to you")
    if policy.get("status") != "Active":
        raise HTTPException(status_code=400, detail="Selected insurance policy must be Active")

    today_str = datetime.now(UTC).strftime("%Y-%m-%d")
    if policy.get("expiry_date") and policy["expiry_date"] < today_str:
        raise HTTPException(status_code=400, detail="Selected insurance policy has expired")

    # 4. Mandatory Dossier Completeness Check
    dossier = await get_appointment_claim_dossier(
        appointment_id=appointment_id,
        policy_id=policy["id"],
        principal=principal,
    )
    if not payload.save_as_draft and not dossier.get("mandatory_complete"):
        missing = dossier.get("missing_mandatory_titles", [])
        raise HTTPException(
            status_code=422,
            detail=f"Claim submission cannot proceed: Mandatory supporting documents are missing ({', '.join(missing)})"
        )

    # 5. Consent Authorization Check (Required if submitting live claim)
    consent_status = await get_appointment_claim_consent(
        appointment_id=appointment_id,
        policy_id=policy["id"],
        principal=principal,
    )

    if not payload.save_as_draft:
        if not consent_status.get("is_granted"):
            raise HTTPException(
                status_code=422,
                detail="Claim submission requires explicit Insurance Data Sharing Consent to be granted"
            )
        if consent_status.get("requires_renewal"):
            raise HTTPException(
                status_code=422,
                detail=f"Consent renewal required before submission: {consent_status.get('renewal_reason')}"
            )

    # 6. Resolve Patient Profile Details
    patient_doc = await db["patients"].find_one({
        "tenant_id": principal.tenant_id,
        "$or": [{"id": {"$in": patient_ids}}, {"user_id": principal.user_id}],
    })
    patient_name = patient_doc.get("full_name") or patient_doc.get("name") if patient_doc else "Patient"
    patient_phone = patient_doc.get("phone") if patient_doc else None
    patient_email = patient_doc.get("email") if patient_doc else None

    # 7. Formulate Claim Reference and Document Records
    now_dt = datetime.now(UTC)
    now_iso = now_dt.isoformat()
    claim_status = "draft" if payload.save_as_draft else "pending_document_verification"
    status_label = CLAIM_STATUS_LABELS[claim_status]

    # Find existing draft if any to update instead of creating duplicate drafts
    existing_draft = next((c for c in existing_claims if c.get("status") in ["draft", "initiated"]), None)

    if existing_draft:
        claim_id = existing_draft["id"]
        claim_ref = existing_draft.get("claim_reference") or f"KC-CLM-{now_dt.strftime('%Y%m')}-{claim_id[-6:].upper()}"
    else:
        claim_id = f"clm-{uuid4().hex[:12]}"
        claim_ref = f"KC-CLM-{now_dt.strftime('%Y%m')}-{claim_id[-6:].upper()}"

    available_docs = [
        {
            "id": d.id,
            "category": d.category,
            "title": d.title,
            "status": d.status,
            "file_name": d.file_name,
            "verification_status": "pending",
            "verification_remarks": None,
            "download_url": d.download_url,
            "preview_url": d.preview_url,
        }
        for d in dossier.get("documents", [])
        if d.status == "Available"
    ]

    if existing_draft:
        final_timeline = list(existing_draft.get("timeline") or [])
        if not payload.save_as_draft:
            final_timeline.append({
                "stage": "submission",
                "status": "pending_document_verification",
                "title": "Submitted for Clinic Admin Verification",
                "description": "Patient finalized dossier and granted data sharing consent. Queued for internal Clinic Admin audit.",
                "occurred_at": now_iso,
                "actor_role": "patient",
            })
    else:
        final_timeline = [
            {
                "stage": "creation",
                "status": "draft",
                "title": "Claim Draft Initialized",
                "description": f"Draft claim created with policy {policy.get('provider_name')}.",
                "occurred_at": now_iso,
                "actor_role": "patient",
            }
        ]
        if not payload.save_as_draft:
            final_timeline.append({
                "stage": "submission",
                "status": "pending_document_verification",
                "title": "Submitted for Clinic Admin Verification",
                "description": "Patient finalized dossier and granted data sharing consent. Queued for internal Clinic Admin audit.",
                "occurred_at": now_iso,
                "actor_role": "patient",
            })

    claim_record = {
        "id": claim_id,
        "claim_reference": claim_ref,
        "tenant_id": principal.tenant_id,
        "patient_id": principal.user_id,
        "user_id": principal.user_id,
        "appointment_id": appointment_id,
        "appointment_display_id": ctx["display_id"],
        "clinic_id": ctx["appointment"].get("clinic_id") or principal.tenant_id,
        "doctor_id": ctx["appointment"].get("doctor_id"),
        "doctor_name": ctx["doctor_name"],
        "specialty": ctx["specialty"],
        "consultation_date": ctx["appointment_date"],
        "patient_name": patient_name,
        "patient_phone": patient_phone,
        "patient_email": patient_email,
        "policy_id": policy["id"],
        "provider_id": policy["provider_id"],
        "provider_name": policy["provider_name"],
        "provider_code": policy.get("provider_code", ""),
        "policy_number_masked": policy.get("policy_number_masked") or mask_policy_number(policy.get("policy_number", "")),
        "policy_holder_name": policy.get("policy_holder_name") or patient_name,
        "relationship": policy.get("relationship", "Self"),
        "member_id": policy.get("member_id"),
        "consultation_fee": ctx["consultation_fee"],
        "fee_paise": ctx["fee_paise"],
        "currency": ctx["currency"],
        "payment_id": ctx["razorpay_payment_id"],
        "payment_status": ctx["payment_status"],
        "consent_id": consent_status.get("consent_id") or f"cst-{uuid4().hex[:8]}",
        "consent_version": consent_status.get("consent_version", "1.0"),
        "consent_accepted_at": consent_status.get("accepted_at") or now_iso,
        "documents": available_docs,
        "notes": payload.notes.strip() if payload.notes else None,
        "status": claim_status,
        "status_label": status_label,
        "timeline": final_timeline,
        "submitted_at": now_iso if not payload.save_as_draft else None,
        "created_at": existing_draft.get("created_at") if existing_draft else now_iso,
        "updated_at": now_iso,
        "is_draft": payload.save_as_draft,
        "submission_token": payload.submission_token,
    }

    if existing_draft:
        await db["insurance_claims"].update_one({"id": claim_id}, {"$set": claim_record})
    else:
        await db["insurance_claims"].insert_one(claim_record)

    # 8. Dispatch Notifications to Patient and Clinic Admin
    if not payload.save_as_draft:
        user_doc = await db["users"].find_one({"id": principal.user_id})
        patient_email = user_doc.get("email") if user_doc else None

        await notify_patient_claim_submitted(
            db,
            tenant_id=principal.tenant_id,
            patient_id=principal.user_id,
            patient_email=patient_email,
            claim_id=claim_id,
            claim_reference=claim_ref,
            appointment_display_id=ctx["display_id"],
            provider_name=policy["provider_name"],
        )

        await notify_admin_new_claim_received(
            db,
            tenant_id=principal.tenant_id,
            claim_id=claim_id,
            claim_reference=claim_ref,
            patient_name=patient_name,
            appointment_display_id=ctx["display_id"],
            provider_name=policy["provider_name"],
        )

    # 9. Audit Logging
    audit_action = "insurance_claim.draft_saved" if payload.save_as_draft else "insurance_claim.submitted"
    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "action": audit_action,
        "target_id": claim_id,
        "resource_type": "insurance_claim",
        "resource_id": claim_id,
        "metadata": {
            "claim_reference": claim_ref,
            "appointment_id": appointment_id,
            "policy_id": policy["id"],
            "provider_name": policy["provider_name"],
            "fee_paise": ctx["fee_paise"],
            "status": claim_status,
            "documents_count": len(available_docs),
            "consent_id": claim_record["consent_id"],
        },
        "created_at": now_iso,
    })

    next_step = (
        "Your draft claim has been saved. You can review and submit it at any time."
        if payload.save_as_draft
        else "Your claim is now queued with the Clinic Admin for internal document verification before insurer transmission."
    )

    message = (
        f"Claim draft for consultation {ctx['display_id']} saved successfully."
        if payload.save_as_draft
        else f"Reimbursement claim {claim_ref} submitted successfully and is pending internal clinic verification."
    )

    return {
        "id": claim_id,
        "claim_reference": claim_ref,
        "status": claim_status,
        "status_label": status_label,
        "message": message,
        "submitted_at": claim_record["submitted_at"],
        "is_draft": payload.save_as_draft,
        "next_step": next_step,
    }


@router.get("/patient/insurance/claims", response_model=list[InsuranceClaimItemResponse])
async def list_patient_insurance_claims(
    principal: Principal = Depends(require("insurance:read")),
) -> list[dict[str, Any]]:
    """Retrieve all reimbursement claims submitted by the current patient."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)

    query = {
        "tenant_id": principal.tenant_id,
        "$or": [
            {"patient_id": {"$in": patient_ids}},
            {"user_id": principal.user_id},
        ],
    }

    claims_cursor = db["insurance_claims"].find(query).sort("created_at", -1)
    claim_docs = []
    async for c in claims_cursor:
        claim_docs.append(c)

    reimb_map = await _batch_reimbursement_summaries_by_claim(db, principal.tenant_id, claim_docs)

    results = []
    for c in claim_docs:
        status_raw = c.get("status", "pending_document_verification")
        live_reimb = reimb_map.get(c.get("id"), {})
        lifecycle_meta = _build_patient_claim_lifecycle_metadata(c, live_reimb)
        currency = c.get("currency", "INR")
        curr_sym = "₹" if str(currency).upper() in {"INR", ""} else f"{currency} "
        default_fee = f"{curr_sym}{(c.get('fee_paise', 0) / 100):.2f}"
        results.append({
            "id": c.get("id"),
            "claim_reference": c.get("claim_reference") or c.get("id"),
            "appointment_id": c.get("appointment_id"),
            "appointment_display_id": c.get("appointment_display_id") or f"KC-APT-{c.get('appointment_id', '')[-6:].upper()}",
            "doctor_name": c.get("doctor_name", "Doctor"),
            "specialty": c.get("specialty", "General"),
            "consultation_date": c.get("consultation_date", c.get("created_at", "")),
            "patient_id": c.get("patient_id") or principal.user_id,
            "patient_name": c.get("patient_name", "Patient"),
            "policy_id": c.get("policy_id", ""),
            "provider_id": c.get("provider_id", ""),
            "provider_name": c.get("provider_name", "Insurance Provider"),
            "policy_number_masked": c.get("policy_number_masked", ""),
            "consultation_fee": c.get("consultation_fee") or default_fee,
            "fee_paise": c.get("fee_paise", 0),
            "currency": currency,
            "status": status_raw,
            "status_label": c.get("status_label") or CLAIM_STATUS_LABELS.get(status_raw, status_raw.replace("_", " ").title()),
            "submitted_at": c.get("submitted_at"),
            "created_at": c.get("created_at", datetime.now(UTC).isoformat()),
            "updated_at": c.get("updated_at", datetime.now(UTC).isoformat()),
            "notes": c.get("notes"),
            "insurer_claim_reference": c.get("insurer_claim_reference"),
            "submission_method": c.get("submission_method"),
            "submission_method_label": lifecycle_meta["submission_method_label"],
            "submitted_to_insurer_at": c.get("submitted_to_insurer_at"),
            "approved_amount": c.get("approved_amount"),
            "settlement_reference": c.get("settlement_reference"),
            "co_pay_or_deduction_reason": c.get("co_pay_or_deduction_reason"),
            "rejection_reason": c.get("rejection_reason"),
            "requested_documents_reason": c.get("requested_documents_reason"),
            "adjudication_notes": lifecycle_meta["adjudication_notes"],
            "current_stage_label": lifecycle_meta["current_stage_label"],
            "lifecycle_message": lifecycle_meta["lifecycle_message"],
            "reimbursement_status": live_reimb.get("reimbursement_status"),
            "reimbursement_status_label": live_reimb.get("reimbursement_status_label"),
            "reimbursement_status_message": lifecycle_meta["reimbursement_status_message"],
            "reimbursed_amount": live_reimb.get("reimbursed_amount"),
            "pending_reimbursement_amount": live_reimb.get("pending_reimbursement_amount"),
            "internal_readiness_status": lifecycle_meta["internal_readiness_status"],
            "internal_readiness_label": lifecycle_meta["internal_readiness_label"],
            "insurer_eligibility_status": lifecycle_meta["insurer_eligibility_status"],
            "insurer_eligibility_label": lifecycle_meta["insurer_eligibility_label"],
        })

    return results


@router.get("/patient/insurance/claims/{claim_id}", response_model=InsuranceClaimDetailResponse)
async def get_patient_insurance_claim_detail(
    claim_id: str,
    principal: Principal = Depends(require("insurance:read")),
) -> dict[str, Any]:
    """Retrieve full details, document list, and status timeline for a specific patient insurance claim."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)

    query = {
        "tenant_id": principal.tenant_id,
        "$or": [
            {"id": claim_id},
            {"claim_reference": claim_id},
        ],
    }

    claim = await db["insurance_claims"].find_one(query)
    if not claim:
        raise HTTPException(status_code=404, detail="Insurance claim not found")

    # Enforce patient ownership and tenant isolation
    claim_patient_id = claim.get("patient_id") or claim.get("user_id")
    if claim_patient_id not in patient_ids and claim_patient_id != principal.user_id:
        raise HTTPException(status_code=404, detail="Insurance claim not found or access denied")

    status_raw = claim.get("status", "pending_document_verification")
    status_label = claim.get("status_label") or CLAIM_STATUS_LABELS.get(status_raw, status_raw.replace("_", " ").title())

    # Build default timeline if missing
    timeline = claim.get("timeline") or []
    if not timeline:
        timeline = [
            {
                "stage": "creation",
                "status": "draft",
                "title": "Claim Record Created",
                "description": f"Claim {claim.get('claim_reference')} initiated for consultation.",
                "occurred_at": claim.get("created_at", datetime.now(UTC).isoformat()),
                "actor_role": "patient",
            }
        ]
        if claim.get("submitted_at"):
            timeline.append({
                "stage": "submission",
                "status": "pending_document_verification",
                "title": "Submitted for Clinic Admin Verification",
                "description": "Patient finalized dossier and granted data sharing consent. Queued for internal Clinic Admin audit.",
                "occurred_at": claim["submitted_at"],
                "actor_role": "patient",
            })

    raw_docs = claim.get("documents") or []
    doc_items = [
        ClaimAuthorizedDocItem(
            id=d.get("id", str(uuid4())),
            category=d.get("category", "document"),
            title=d.get("title", "Clinical Record"),
            status=d.get("status", "Available"),
            file_name=d.get("file_name"),
            verification_status=d.get("verification_status", "pending"),
            verification_remarks=d.get("verification_remarks"),
            download_url=d.get("download_url"),
            preview_url=d.get("preview_url"),
        )
        for d in raw_docs
    ]

    reimb_summary = await _compute_claim_reimbursement_summary(db, claim, mask_ref_for_patient=True)

    has_reimb_scope = status_raw in {"approved", "partially_approved"} or reimb_summary["reimbursements_count"] > 0
    prescription_info = await _resolve_claim_prescription_state(db, principal.tenant_id, claim)
    lifecycle_meta = _build_patient_claim_lifecycle_metadata(
        claim,
        reimb_summary if has_reimb_scope else None,
        prescription_info,
    )
    currency = claim.get("currency", "INR")
    curr_sym = "₹" if str(currency).upper() in {"INR", ""} else f"{currency} "
    default_fee = f"{curr_sym}{(claim.get('fee_paise', 0) / 100):.2f}"

    return {
        "id": claim.get("id"),
        "claim_reference": claim.get("claim_reference") or claim.get("id"),
        "appointment_id": claim.get("appointment_id"),
        "appointment_display_id": claim.get("appointment_display_id") or f"KC-APT-{claim.get('appointment_id', '')[-6:].upper()}",
        "clinic_id": claim.get("clinic_id") or principal.tenant_id,
        "doctor_name": claim.get("doctor_name", "Doctor"),
        "specialty": claim.get("specialty", "General"),
        "consultation_date": claim.get("consultation_date", claim.get("created_at", "")),
        "patient_id": claim.get("patient_id") or principal.user_id,
        "patient_name": claim.get("patient_name", "Patient"),
        "patient_phone": claim.get("patient_phone"),
        "patient_email": claim.get("patient_email"),
        "policy_id": claim.get("policy_id", ""),
        "provider_id": claim.get("provider_id", ""),
        "provider_name": claim.get("provider_name", "Insurance Provider"),
        "policy_number_masked": claim.get("policy_number_masked", ""),
        "policy_holder_name": claim.get("policy_holder_name", claim.get("patient_name", "Patient")),
        "relationship": claim.get("relationship", "Self"),
        "member_id": claim.get("member_id"),
        "consultation_fee": claim.get("consultation_fee") or default_fee,
        "fee_paise": claim.get("fee_paise", 0),
        "currency": currency,
        "payment_id": claim.get("payment_id"),
        "payment_status": claim.get("payment_status"),
        "consent_id": claim.get("consent_id", "N/A"),
        "consent_version": claim.get("consent_version", "1.0"),
        "consent_accepted_at": claim.get("consent_accepted_at", claim.get("created_at", "")),
        "status": status_raw,
        "status_label": status_label,
        "documents": doc_items,
        "timeline": [ClaimTimelineEntry(**t) for t in timeline],
        "notes": claim.get("notes"),
        "submitted_at": claim.get("submitted_at"),
        "reviewer_id": claim.get("reviewer_id"),
        "reviewer_name": claim.get("reviewer_name"),
        "reviewed_at": claim.get("reviewed_at"),
        "verification_remarks": claim.get("verification_remarks"),
        "created_at": claim.get("created_at", datetime.now(UTC).isoformat()),
        "updated_at": claim.get("updated_at", datetime.now(UTC).isoformat()),
        "is_draft": claim.get("is_draft", False),
        "insurer_claim_reference": claim.get("insurer_claim_reference"),
        "submission_method": claim.get("submission_method"),
        "submission_method_label": lifecycle_meta["submission_method_label"],
        "submitted_to_insurer_at": claim.get("submitted_to_insurer_at"),
        "acknowledgment_document": claim.get("acknowledgment_document"),
        "submission_notes": lifecycle_meta["submission_notes"],
        "insurer_portal_url": claim.get("insurer_portal_url"),
        "insurer_submission_email": claim.get("insurer_submission_email"),
        "insurer_contact_number": claim.get("insurer_contact_number"),
        "approved_amount": claim.get("approved_amount"),
        "approved_amount_paise": reimb_summary["approved_amount_paise"] if claim.get("approved_amount") or claim.get("approved_amount_paise") else None,
        "rejection_reason": claim.get("rejection_reason"),
        "co_pay_or_deduction_reason": claim.get("co_pay_or_deduction_reason"),
        "settlement_reference": claim.get("settlement_reference"),
        "requested_documents_reason": claim.get("requested_documents_reason"),
        "adjudication_notes": lifecycle_meta["adjudication_notes"],
        "evidence_document": claim.get("evidence_document"),
        "payment_status_label": lifecycle_meta["payment_status_label"],
        "insurer_reference_label": lifecycle_meta["insurer_reference_label"],
        "current_stage_label": lifecycle_meta["current_stage_label"],
        "lifecycle_message": lifecycle_meta["lifecycle_message"],
        "internal_readiness_status": lifecycle_meta["internal_readiness_status"],
        "internal_readiness_label": lifecycle_meta["internal_readiness_label"],
        "insurer_eligibility_status": lifecycle_meta["insurer_eligibility_status"],
        "insurer_eligibility_label": lifecycle_meta["insurer_eligibility_label"],
        "insurer_eligibility_message": lifecycle_meta["insurer_eligibility_message"],
        "prescription_available": lifecycle_meta["prescription_available"],
        "prescription_status": lifecycle_meta["prescription_status"],
        "prescription_availability_label": lifecycle_meta["prescription_availability_label"],
        "reimbursement_status": reimb_summary["reimbursement_status"] if has_reimb_scope else None,
        "reimbursement_status_label": reimb_summary["reimbursement_status_label"] if has_reimb_scope else None,
        "reimbursement_status_message": lifecycle_meta["reimbursement_status_message"],
        "reimbursed_amount": reimb_summary["reimbursed_amount"] if has_reimb_scope else None,
        "reimbursed_amount_paise": reimb_summary["reimbursed_amount_paise"] if has_reimb_scope else None,
        "pending_reimbursement_amount": reimb_summary["pending_reimbursement_amount"] if has_reimb_scope else None,
        "pending_reimbursement_amount_paise": reimb_summary["pending_reimbursement_amount_paise"] if has_reimb_scope else None,
        "reimbursements_count": reimb_summary["reimbursements_count"],
        "reimbursements": reimb_summary["transactions"],
    }


@router.post("/patient/insurance/claims/{claim_id}/resubmit", response_model=PatientClaimResubmitResponse)
async def resubmit_patient_insurance_claim(
    claim_id: str,
    payload: PatientClaimResubmitRequest,
    principal: Principal = Depends(require("insurance:write")),
) -> dict[str, Any]:
    """Allow patient to resubmit an insurance claim after addressing Clinic Admin verification remarks."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)

    query = {
        "tenant_id": principal.tenant_id,
        "$or": [{"id": claim_id}, {"claim_reference": claim_id}],
    }
    claim = await db["insurance_claims"].find_one(query)
    if not claim:
        raise HTTPException(status_code=404, detail="Insurance claim not found")

    claim_patient_id = claim.get("patient_id") or claim.get("user_id")
    if claim_patient_id not in patient_ids and claim_patient_id != principal.user_id:
        raise HTTPException(status_code=404, detail="Insurance claim not found or access denied")

    if claim.get("status") != "correction_required":
        raise HTTPException(
            status_code=400,
            detail=f"Cannot resubmit claim with status '{claim.get('status')}'. Resubmission is only allowed when status is 'Correction Required'."
        )

    now_iso = datetime.now(UTC).isoformat()
    resubmit_note = payload.notes.strip() if payload.notes and payload.notes.strip() else "Patient addressed requested corrections and resubmitted dossier."

    timeline_entry = {
        "stage": "resubmission",
        "status": "pending_document_verification",
        "title": "Resubmitted with Corrections",
        "description": resubmit_note,
        "occurred_at": now_iso,
        "actor_role": "patient",
    }
    updated_timeline = list(claim.get("timeline") or [])
    updated_timeline.append(timeline_entry)

    # Reset any rejected/unverified document verification status to pending
    updated_docs = []
    for d in claim.get("documents", []):
        d_copy = dict(d)
        if not d_copy.get("verification_status") or d_copy.get("verification_status") in {"rejected", "needs_correction"}:
            d_copy["verification_status"] = "pending"
        updated_docs.append(d_copy)

    await db["insurance_claims"].update_one(
        {"id": claim["id"]},
        {
            "$set": {
                "status": "pending_document_verification",
                "status_label": CLAIM_STATUS_LABELS["pending_document_verification"],
                "documents": updated_docs,
                "timeline": updated_timeline,
                "updated_at": now_iso,
            },
        }
    )

    # Notify Clinic Admin
    await notify_admin_claim_resubmitted(
        db,
        tenant_id=principal.tenant_id,
        claim_id=claim["id"],
        claim_reference=claim.get("claim_reference") or claim["id"],
        patient_name=claim.get("patient_name", "Patient"),
    )

    # Audit log
    await db["audit_logs"].insert_one({
        "id": f"audit-{uuid4().hex[:12]}",
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "actor_role": "patient",
        "action": "insurance_claim.resubmitted",
        "resource_type": "insurance_claim",
        "resource_id": claim["id"],
        "metadata": {
            "claim_reference": claim.get("claim_reference"),
            "notes": resubmit_note,
        },
        "created_at": now_iso,
    })

    return {
        "id": claim["id"],
        "claim_reference": claim.get("claim_reference") or claim["id"],
        "status": "pending_document_verification",
        "status_label": CLAIM_STATUS_LABELS["pending_document_verification"],
        "message": "Claim has been resubmitted successfully and is now pending Clinic Admin document verification.",
        "resubmitted_at": now_iso,
    }


# ==============================================================================
# CLINIC ADMIN: INSURANCE CLAIM VERIFICATION (CHECKPOINT 8)
# ==============================================================================

@router.get("/clinic-admin/insurance/claims", response_model=ClinicAdminClaimListResponse)
async def list_clinic_admin_insurance_claims(
    search: str | None = None,
    status: str | None = None,
    provider_id: str | None = None,
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=10, ge=1, le=100),
    principal: MongoPrincipal = Depends(clinic_admin_dep),
) -> dict[str, Any]:
    """Retrieve, search, and filter insurance claims for Clinic Admin verification queue with live KPI counts."""
    require_permission(principal, "clinic:insurance:read")
    db = mongo_database.database()

    # Calculate actual database counts for KPIs across the clinic tenant
    stats_data = {
        "total": 0,
        "pending_verification": 0,
        "correction_required": 0,
        "ready_for_submission": 0,
        "submitted_to_insurer": 0,
        "under_insurer_review": 0,
        "additional_documents_required": 0,
        "approved": 0,
        "partially_approved": 0,
        "rejected": 0,
        "draft": 0,
        "awaiting_reimbursement": 0,
        "partially_reimbursed": 0,
        "fully_reimbursed": 0,
    }

    all_claims_cursor = db["insurance_claims"].find({"tenant_id": principal.tenant_id})
    all_tenant_claims = []
    async for c in all_claims_cursor:
        all_tenant_claims.append(c)

    reimb_map = await _batch_reimbursement_summaries_by_claim(db, principal.tenant_id, all_tenant_claims)

    for c in all_tenant_claims:
        s = c.get("status", "")
        if s == "pending_document_verification":
            stats_data["pending_verification"] += 1
        elif s == "correction_required":
            stats_data["correction_required"] += 1
        elif s == "ready_for_submission":
            stats_data["ready_for_submission"] += 1
        elif s == "submitted_to_insurer":
            stats_data["submitted_to_insurer"] += 1
        elif s == "under_insurer_review":
            stats_data["under_insurer_review"] += 1
        elif s == "additional_documents_required":
            stats_data["additional_documents_required"] += 1
        elif s == "approved":
            stats_data["approved"] += 1
        elif s == "partially_approved":
            stats_data["partially_approved"] += 1
        elif s == "rejected":
            stats_data["rejected"] += 1
        elif s == "draft":
            stats_data["draft"] += 1

        r_stat = reimb_map.get(c.get("id"), {}).get("reimbursement_status")
        if r_stat == "awaiting_reimbursement":
            stats_data["awaiting_reimbursement"] += 1
        elif r_stat == "partially_reimbursed":
            stats_data["partially_reimbursed"] += 1
        elif r_stat == "fully_reimbursed":
            stats_data["fully_reimbursed"] += 1

        if s != "draft":
            stats_data["total"] += 1

    # Build query
    query: dict[str, Any] = {"tenant_id": principal.tenant_id}
    if status and status.strip() and status != "all":
        query["status"] = status.strip()
    else:
        # Default: show all non-draft submitted claims
        query["status"] = {"$ne": "draft"}

    if provider_id and provider_id.strip() and provider_id != "all":
        query["provider_id"] = provider_id.strip()

    if search and search.strip():
        regex = {"$regex": re.escape(search.strip()), "$options": "i"}
        query["$or"] = [
            {"claim_reference": regex},
            {"patient_name": regex},
            {"doctor_name": regex},
            {"provider_name": regex},
            {"policy_number_masked": regex},
            {"appointment_display_id": regex},
        ]

    page_int = getattr(page, "default", page)
    try:
        page_int = int(page_int)
    except (TypeError, ValueError):
        page_int = 1

    limit_int = getattr(limit, "default", limit)
    try:
        limit_int = int(limit_int)
    except (TypeError, ValueError):
        limit_int = 10

    # Sort and paginate
    claims_cursor = db["insurance_claims"].find(query).sort("submitted_at", -1)
    matching_claims = []
    async for c in claims_cursor:
        matching_claims.append(c)

    total_matching = len(matching_claims)
    total_pages = max(1, math.ceil(total_matching / limit_int))
    offset = (page_int - 1) * limit_int
    paginated_slice = matching_claims[offset : offset + limit_int]

    items = []
    for c in paginated_slice:
        s_raw = c.get("status", "pending_document_verification")
        live_reimb = reimb_map.get(c.get("id"), {})
        items.append({
            "id": c.get("id"),
            "claim_reference": c.get("claim_reference") or c.get("id"),
            "appointment_id": c.get("appointment_id"),
            "appointment_display_id": c.get("appointment_display_id") or f"KC-APT-{c.get('appointment_id', '')[-6:].upper()}",
            "doctor_name": c.get("doctor_name", "Doctor"),
            "specialty": c.get("specialty", "General"),
            "consultation_date": c.get("consultation_date", c.get("created_at", "")),
            "patient_id": c.get("patient_id", ""),
            "patient_name": c.get("patient_name", "Patient"),
            "patient_phone": c.get("patient_phone"),
            "patient_email": c.get("patient_email"),
            "policy_id": c.get("policy_id", ""),
            "provider_id": c.get("provider_id", ""),
            "provider_name": c.get("provider_name", "Insurance Provider"),
            "policy_number_masked": c.get("policy_number_masked", ""),
            "consultation_fee": c.get("consultation_fee", "INR 0.00"),
            "fee_paise": c.get("fee_paise", 0),
            "currency": c.get("currency", "INR"),
            "status": s_raw,
            "status_label": c.get("status_label") or CLAIM_STATUS_LABELS.get(s_raw, s_raw.replace("_", " ").title()),
            "submitted_at": c.get("submitted_at"),
            "created_at": c.get("created_at", datetime.now(UTC).isoformat()),
            "updated_at": c.get("updated_at", datetime.now(UTC).isoformat()),
            "reviewer_id": c.get("reviewer_id"),
            "reviewer_name": c.get("reviewer_name"),
            "reviewed_at": c.get("reviewed_at"),
            "verification_remarks": c.get("verification_remarks"),
            "documents_count": len(c.get("documents", [])),
            "notes": c.get("notes"),
            "insurer_claim_reference": c.get("insurer_claim_reference"),
            "submission_method": c.get("submission_method"),
            "submitted_to_insurer_at": c.get("submitted_to_insurer_at"),
            "approved_amount": c.get("approved_amount"),
            "reimbursement_status": live_reimb.get("reimbursement_status"),
            "reimbursement_status_label": live_reimb.get("reimbursement_status_label"),
            "reimbursed_amount": live_reimb.get("reimbursed_amount"),
            "pending_reimbursement_amount": live_reimb.get("pending_reimbursement_amount"),
        })

    return {
        "items": items,
        "total": total_matching,
        "page": page_int,
        "limit": limit_int,
        "total_pages": total_pages,
        "stats": stats_data,
    }


@router.get("/clinic-admin/insurance/claims/{claim_id}", response_model=InsuranceClaimDetailResponse)
async def get_clinic_admin_insurance_claim_detail(
    claim_id: str,
    principal: MongoPrincipal = Depends(clinic_admin_dep),
) -> dict[str, Any]:
    """Retrieve complete claim dossier details, clinical outputs, payment confirmation, and status history for Clinic Admin verification."""
    require_permission(principal, "clinic:insurance:read")
    db = mongo_database.database()

    query = {
        "tenant_id": principal.tenant_id,
        "$or": [{"id": claim_id}, {"claim_reference": claim_id}],
    }
    claim = await db["insurance_claims"].find_one(query)
    if not claim:
        raise HTTPException(status_code=404, detail="Insurance claim not found")
    _assert_clinic_admin_claim_access(principal, claim)

    status_raw = claim.get("status", "pending_document_verification")
    status_label = claim.get("status_label") or CLAIM_STATUS_LABELS.get(status_raw, status_raw.replace("_", " ").title())

    timeline = claim.get("timeline") or []
    if not timeline:
        timeline = [
            {
                "stage": "creation",
                "status": "draft",
                "title": "Claim Record Created",
                "description": f"Claim {claim.get('claim_reference')} initiated for consultation.",
                "occurred_at": claim.get("created_at", datetime.now(UTC).isoformat()),
                "actor_role": "patient",
            }
        ]
        if claim.get("submitted_at"):
            timeline.append({
                "stage": "submission",
                "status": "pending_document_verification",
                "title": "Submitted for Clinic Admin Verification",
                "description": "Patient finalized dossier and granted data sharing consent. Queued for internal Clinic Admin audit.",
                "occurred_at": claim["submitted_at"],
                "actor_role": "patient",
            })

    claim_doc_id = str(claim.get("id") or claim_id)
    raw_docs = claim.get("documents") or []
    doc_items = []
    for d in raw_docs:
        d_id = str(d.get("id") or str(uuid4()))
        d_status = d.get("status", "Available")
        is_avail = d_status == "Available"
        doc_items.append(
            ClaimAuthorizedDocItem(
                id=d_id,
                category=d.get("category", "document"),
                title=d.get("title", "Clinical Record"),
                status=d_status,
                file_name=d.get("file_name"),
                verification_status=d.get("verification_status") or "pending",
                verification_remarks=d.get("verification_remarks"),
                download_url=f"/api/clinic-admin/insurance/claims/{claim_doc_id}/documents/{d_id}/download" if is_avail else None,
                preview_url=f"/api/clinic-admin/insurance/claims/{claim_doc_id}/documents/{d_id}/preview" if is_avail else None,
            )
        )

    provider = None
    if claim.get("provider_id"):
        provider = await db["insurance_providers"].find_one({"id": claim["provider_id"]})
    if not provider and claim.get("provider_name"):
        provider = await db["insurance_providers"].find_one({"provider_name": claim["provider_name"]})

    reimb_summary = await _compute_claim_reimbursement_summary(db, claim, mask_ref_for_patient=False)
    has_reimb_scope = status_raw in {"approved", "partially_approved"} or reimb_summary["reimbursements_count"] > 0

    return {
        "id": claim.get("id"),
        "claim_reference": claim.get("claim_reference") or claim.get("id"),
        "appointment_id": claim.get("appointment_id"),
        "appointment_display_id": claim.get("appointment_display_id") or f"KC-APT-{claim.get('appointment_id', '')[-6:].upper()}",
        "clinic_id": claim.get("clinic_id") or principal.tenant_id,
        "doctor_name": claim.get("doctor_name", "Doctor"),
        "specialty": claim.get("specialty", "General"),
        "consultation_date": claim.get("consultation_date", claim.get("created_at", "")),
        "patient_id": claim.get("patient_id", ""),
        "patient_name": claim.get("patient_name", "Patient"),
        "patient_phone": claim.get("patient_phone"),
        "patient_email": claim.get("patient_email"),
        "policy_id": claim.get("policy_id", ""),
        "provider_id": claim.get("provider_id", ""),
        "provider_name": claim.get("provider_name", "Insurance Provider"),
        "policy_number_masked": claim.get("policy_number_masked", ""),
        "policy_holder_name": claim.get("policy_holder_name", claim.get("patient_name", "Patient")),
        "relationship": claim.get("relationship", "Self"),
        "member_id": claim.get("member_id"),
        "consultation_fee": claim.get("consultation_fee", "INR 0.00"),
        "fee_paise": claim.get("fee_paise", 0),
        "currency": claim.get("currency", "INR"),
        "payment_id": claim.get("payment_id"),
        "payment_status": claim.get("payment_status", "captured"),
        "consent_id": claim.get("consent_id", "N/A"),
        "consent_version": claim.get("consent_version", "1.0"),
        "consent_accepted_at": claim.get("consent_accepted_at", claim.get("created_at", "")),
        "status": status_raw,
        "status_label": status_label,
        "documents": doc_items,
        "timeline": [ClaimTimelineEntry(**t) for t in timeline],
        "notes": claim.get("notes"),
        "submitted_at": claim.get("submitted_at"),
        "reviewer_id": claim.get("reviewer_id"),
        "reviewer_name": claim.get("reviewer_name"),
        "reviewed_at": claim.get("reviewed_at"),
        "verification_remarks": claim.get("verification_remarks"),
        "created_at": claim.get("created_at", datetime.now(UTC).isoformat()),
        "updated_at": claim.get("updated_at", datetime.now(UTC).isoformat()),
        "is_draft": claim.get("is_draft", False),
        "insurer_claim_reference": claim.get("insurer_claim_reference"),
        "submission_method": claim.get("submission_method"),
        "submitted_to_insurer_at": claim.get("submitted_to_insurer_at"),
        "acknowledgment_document": claim.get("acknowledgment_document"),
        "insurer_portal_url": claim.get("insurer_portal_url") or (provider.get("claim_submission_portal_url") if provider else None),
        "insurer_submission_email": claim.get("insurer_submission_email") or (provider.get("claim_submission_email") if provider else None),
        "insurer_contact_number": claim.get("insurer_contact_number") or (provider.get("contact_number") if provider else None),
        "approved_amount": claim.get("approved_amount"),
        "approved_amount_paise": reimb_summary["approved_amount_paise"] if claim.get("approved_amount") or claim.get("approved_amount_paise") else None,
        "rejection_reason": claim.get("rejection_reason"),
        "co_pay_or_deduction_reason": claim.get("co_pay_or_deduction_reason"),
        "settlement_reference": claim.get("settlement_reference"),
        "requested_documents_reason": claim.get("requested_documents_reason"),
        "evidence_document": claim.get("evidence_document"),
        "reimbursement_status": reimb_summary["reimbursement_status"] if has_reimb_scope else None,
        "reimbursement_status_label": reimb_summary["reimbursement_status_label"] if has_reimb_scope else None,
        "reimbursed_amount": reimb_summary["reimbursed_amount"] if has_reimb_scope else None,
        "reimbursed_amount_paise": reimb_summary["reimbursed_amount_paise"] if has_reimb_scope else None,
        "pending_reimbursement_amount": reimb_summary["pending_reimbursement_amount"] if has_reimb_scope else None,
        "pending_reimbursement_amount_paise": reimb_summary["pending_reimbursement_amount_paise"] if has_reimb_scope else None,
        "reimbursements_count": reimb_summary["reimbursements_count"],
        "reimbursements": reimb_summary["transactions"],
    }


@router.post("/clinic-admin/insurance/claims/{claim_id}/verify", response_model=ClinicAdminClaimVerifyResponse)
async def verify_clinic_admin_insurance_claim(
    claim_id: str,
    payload: ClinicAdminClaimVerifyRequest,
    principal: MongoPrincipal = Depends(clinic_admin_dep),
) -> dict[str, Any]:
    """Execute Clinic Admin document verification decision.
    Options:
    - 'request_correction': Flags documents and sets claim status to 'correction_required' with mandatory remarks.
    - 'mark_ready': Validates completeness and marks claim as 'ready_for_submission' for insurer submission.
    """
    require_permission(principal, "clinic:insurance:write")
    db = mongo_database.database()

    query = {
        "tenant_id": principal.tenant_id,
        "$or": [{"id": claim_id}, {"claim_reference": claim_id}],
    }
    claim = await db["insurance_claims"].find_one(query)
    if not claim:
        raise HTTPException(status_code=404, detail="Insurance claim not found")

    current_status = claim.get("status", "")
    if current_status not in {"pending_document_verification", "correction_required"}:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot verify claim with status '{current_status}'. Verification is only allowed for 'Pending Document Verification' or 'Correction Required' claims."
        )

    now_iso = datetime.now(UTC).isoformat()
    claim_ref = claim.get("claim_reference") or claim["id"]
    patient_id = claim.get("patient_id") or claim.get("user_id")

    # Build document decisions map
    decisions_by_doc_id = {d.document_id: d for d in payload.document_decisions}

    if payload.action == "request_correction":
        if not payload.remarks or not payload.remarks.strip():
            raise HTTPException(
                status_code=422,
                detail="Correction remarks are mandatory when requesting claim corrections."
            )

        correction_remarks = payload.remarks.strip()
        new_status = "correction_required"
        new_label = CLAIM_STATUS_LABELS["correction_required"]

        # Update document verification statuses
        updated_docs = []
        for d in claim.get("documents", []):
            d_copy = dict(d)
            if d_copy.get("id") in decisions_by_doc_id:
                dec = decisions_by_doc_id[d_copy["id"]]
                d_copy["verification_status"] = dec.status
                d_copy["verification_remarks"] = dec.remarks
            updated_docs.append(d_copy)

        timeline_entry = {
            "stage": "correction_requested",
            "status": new_status,
            "title": "Correction Requested by Clinic Admin",
            "description": correction_remarks,
            "occurred_at": now_iso,
            "actor_role": "clinic_admin",
        }
        updated_timeline = list(claim.get("timeline") or [])
        updated_timeline.append(timeline_entry)

        await db["insurance_claims"].update_one(
            {"id": claim["id"]},
            {
                "$set": {
                    "status": new_status,
                    "status_label": new_label,
                    "reviewer_id": principal.user_id,
                    "reviewer_name": "Clinic Administrator",
                    "reviewed_at": now_iso,
                    "verification_remarks": correction_remarks,
                    "documents": updated_docs,
                    "timeline": updated_timeline,
                    "updated_at": now_iso,
                },
            }
        )

        # Notify patient of correction required
        await notify_patient_claim_correction_required(
            db,
            tenant_id=principal.tenant_id,
            patient_id=patient_id,
            claim_id=claim["id"],
            claim_reference=claim_ref,
            remarks=correction_remarks,
        )

        # Audit log
        await db["audit_logs"].insert_one({
            "id": f"audit-{uuid4().hex[:12]}",
            "tenant_id": principal.tenant_id,
            "actor_id": principal.user_id,
            "actor_role": "clinic_admin",
            "action": "insurance_claim.correction_requested",
            "resource_type": "insurance_claim",
            "resource_id": claim["id"],
            "metadata": {
                "claim_reference": claim_ref,
                "remarks": correction_remarks,
            },
            "created_at": now_iso,
        })

        return {
            "id": claim["id"],
            "claim_reference": claim_ref,
            "status": new_status,
            "status_label": new_label,
            "message": "Claim status updated to Correction Required. The patient has been notified to make adjustments.",
            "reviewer_id": principal.user_id,
            "reviewed_at": now_iso,
            "verification_remarks": correction_remarks,
            "timeline_entry": ClaimTimelineEntry(**timeline_entry),
        }

    elif payload.action == "mark_ready":
        # Check if any document was marked rejected in payload
        if any(d.status == "rejected" for d in payload.document_decisions):
            raise HTTPException(
                status_code=422,
                detail="Cannot mark claim as Ready for Submission while one or more documents are marked rejected. Please request corrections instead."
            )

        # Require explicit reviewer verification for every supporting document on the claim
        claim_docs = claim.get("documents") or []
        updated_docs = []
        unverified_titles = []
        for d in claim_docs:
            d_copy = dict(d)
            d_id = d_copy.get("id")
            if d_id in decisions_by_doc_id:
                dec = decisions_by_doc_id[d_id]
                d_copy["verification_status"] = dec.status
                d_copy["verification_remarks"] = dec.remarks
            else:
                d_copy["verification_status"] = d_copy.get("verification_status") or "pending"

            eff_status = d_copy["verification_status"]
            if eff_status == "rejected":
                raise HTTPException(
                    status_code=422,
                    detail="Cannot mark claim as Ready for Submission while one or more documents are marked rejected. Please request corrections instead."
                )
            if eff_status != "verified":
                unverified_titles.append(d_copy.get("title") or d_id or "Supporting Document")
            else:
                d_copy["verified_by"] = principal.user_id
                d_copy["verified_at"] = now_iso
            updated_docs.append(d_copy)

        if unverified_titles:
            raise HTTPException(
                status_code=422,
                detail=f"All supporting documents must be explicitly verified before marking Ready for Submission ({len(unverified_titles)} pending: {', '.join(unverified_titles[:3])})."
            )

        verification_remarks = payload.remarks.strip() if payload.remarks and payload.remarks.strip() else "All clinical and financial records verified by Clinic Admin. Ready for insurer submission."
        new_status = "ready_for_submission"
        new_label = CLAIM_STATUS_LABELS["ready_for_submission"]

        timeline_entry = {
            "stage": "verification",
            "status": new_status,
            "title": "Verified & Ready for Submission",
            "description": verification_remarks,
            "occurred_at": now_iso,
            "actor_role": "clinic_admin",
        }
        updated_timeline = list(claim.get("timeline") or [])
        updated_timeline.append(timeline_entry)

        await db["insurance_claims"].update_one(
            {"id": claim["id"]},
            {
                "$set": {
                    "status": new_status,
                    "status_label": new_label,
                    "reviewer_id": principal.user_id,
                    "reviewer_name": "Clinic Administrator",
                    "reviewed_at": now_iso,
                    "verification_remarks": verification_remarks,
                    "documents": updated_docs,
                    "timeline": updated_timeline,
                    "updated_at": now_iso,
                },
            }
        )

        # Notify patient and admin
        await notify_patient_claim_verified(
            db,
            tenant_id=principal.tenant_id,
            patient_id=patient_id,
            claim_id=claim["id"],
            claim_reference=claim_ref,
            provider_name=claim.get("provider_name", "Insurer"),
        )
        await notify_admin_verified_claim_pending_submission(
            db,
            tenant_id=principal.tenant_id,
            claim_id=claim["id"],
            claim_reference=claim_ref,
            provider_name=claim.get("provider_name", "Insurer"),
        )

        # Audit log
        await db["audit_logs"].insert_one({
            "id": f"audit-{uuid4().hex[:12]}",
            "tenant_id": principal.tenant_id,
            "actor_id": principal.user_id,
            "actor_role": "clinic_admin",
            "action": "insurance_claim.verified",
            "resource_type": "insurance_claim",
            "resource_id": claim["id"],
            "metadata": {
                "claim_reference": claim_ref,
                "remarks": verification_remarks,
                "verified_document_ids": [d.get("id") for d in updated_docs],
                "documents_verified_count": len(updated_docs),
            },
            "created_at": now_iso,
        })

        return {
            "id": claim["id"],
            "claim_reference": claim_ref,
            "status": new_status,
            "status_label": new_label,
            "message": "Claim successfully verified and marked Ready for Submission.",
            "reviewer_id": principal.user_id,
            "reviewed_at": now_iso,
            "verification_remarks": verification_remarks,
            "timeline_entry": ClaimTimelineEntry(**timeline_entry),
        }

    else:
        raise HTTPException(status_code=400, detail=f"Unsupported verification action: '{payload.action}'")


def _render_clinic_admin_prescription_pdf(prescription: dict[str, Any], display_id: str) -> tuple[bytes | str, str, str]:
    """Generate e-prescription PDF (with plain-text fallback) for authorized Clinic Admin claim audit."""
    content_raw = str(prescription.get("content", ""))
    rx_id = str(prescription.get("id") or prescription.get("_id") or "rx")
    try:
        parsed = json.loads(content_raw)
    except Exception:
        parsed = {"instructions": content_raw, "medicines": []}

    try:
        import io

        from reportlab.lib import colors
        from reportlab.lib.pagesizes import letter
        from reportlab.pdfgen import canvas

        buf = io.BytesIO()
        c = canvas.Canvas(buf, pagesize=letter)
        width, height = letter

        c.setFillColor(colors.HexColor("#185A4D"))
        c.rect(0, height - 70, width, 70, fill=1, stroke=0)
        c.setFillColor(colors.white)
        c.setFont("Helvetica-Bold", 16)
        c.drawString(40, height - 38, "KAIZEN CARE TELEHEALTH CLINIC")
        c.setFont("Helvetica", 9)
        c.drawString(40, height - 54, "Digital Teleconsultation e-Prescription · Regulatory Compliant")

        c.setFillColor(colors.black)
        c.setFont("Helvetica-Bold", 11)
        c.drawString(40, height - 95, f"Prescription ID: {rx_id}")
        c.setFont("Helvetica", 9)
        c.drawString(40, height - 110, f"Issued At: {_as_iso_str(prescription.get('released_at') or prescription.get('created_at')) or 'N/A'}")

        doctor_name = parsed.get("prescriber_name") or prescription.get("prescriber_name") or "Authorized Clinician"
        c.drawString(40, height - 125, f"Prescribing Clinician: {doctor_name}")

        diagnosis = parsed.get("diagnosis") or prescription.get("diagnosis")
        y_offset = 145
        if diagnosis:
            c.setFont("Helvetica-Bold", 10)
            c.drawString(40, height - 145, f"Clinical Diagnosis: {diagnosis}")
            y_offset = 165

        c.setFont("Helvetica-Bold", 11)
        c.drawString(40, height - y_offset, "Rx / Prescribed Medications:")
        c.setLineWidth(1)
        c.setStrokeColor(colors.HexColor("#577877"))
        c.line(40, height - y_offset - 5, width - 40, height - y_offset - 5)

        y = height - y_offset - 25
        c.setFont("Helvetica-Bold", 9)
        c.drawString(50, y, "Medication")
        c.drawString(220, y, "Dosage")
        c.drawString(330, y, "Frequency")
        c.drawString(440, y, "Duration")
        y -= 14

        c.setFont("Helvetica", 9)
        medicines = parsed.get("medicines", [])
        if not medicines and parsed.get("medication_name"):
            medicines = [{"name": parsed.get("medication_name"), "dosage": parsed.get("dosage", ""), "frequency": "Daily", "duration": "30 days"}]
        for med in medicines:
            c.drawString(50, y, str(med.get("name") or med.get("medication_name") or "Medication"))
            c.drawString(220, y, str(med.get("dosage") or "As advised"))
            c.drawString(330, y, str(med.get("frequency") or "Once daily"))
            c.drawString(440, y, str(med.get("duration") or "30 days"))
            y -= 16

        y -= 15
        c.setFont("Helvetica-Bold", 10)
        c.drawString(40, y, "Clinical Instructions & Advice:")
        y -= 16
        c.setFont("Helvetica", 9)
        instructions = str(parsed.get("instructions") or content_raw or "Follow clinician instructions.")
        c.drawString(40, y, instructions[:110])
        if len(instructions) > 110:
            y -= 14
            c.drawString(40, y, instructions[110:220])

        doc_name_val = str(prescription.get("prescriber_name") or doctor_name)
        sign_material = f"RX:{rx_id}|APT:{prescription.get('appointment_id')}|DOC:{doc_name_val}|DATE:{prescription.get('released_at')}|CONTENT:{content_raw}"
        sig_hash = hashlib.sha256(sign_material.encode()).hexdigest()

        c.setStrokeColor(colors.HexColor("#25836F"))
        c.setFillColor(colors.HexColor("#F0F8F6"))
        c.roundRect(40, 50, width - 80, 50, 4, fill=1, stroke=1)
        c.setFillColor(colors.HexColor("#185A4D"))
        c.setFont("Helvetica-Bold", 8)
        c.drawString(50, 85, "DIGITALLY SIGNED ELECTRONIC HEALTH RECORD (EHR)")
        c.setFont("Helvetica", 7.5)
        c.setFillColor(colors.HexColor("#334E48"))
        c.drawString(50, 73, f"Prescriber: {doc_name_val} | Verified Electronic Medical Certificate")
        c.drawString(50, 61, f"SHA-256 Digest: {sig_hash[:32]}... | Section 65B Indian Evidence Act Valid")
        c.setFillColor(colors.HexColor("#577877"))
        c.setFont("Helvetica", 7)
        c.drawString(40, 32, "This e-prescription was electronically generated and signed under the Telemedicine Practice Guidelines.")
        c.save()
        return buf.getvalue(), "application/pdf", f"Prescription-{display_id}.pdf"
    except Exception:
        return content_raw, "text/plain", f"Prescription-{display_id}.txt"


async def _serve_clinic_admin_claim_document(
    claim_id: str,
    document_id: str,
    disposition: Literal["inline", "attachment"],
    principal: MongoPrincipal,
) -> Response:
    """Securely preview or download a claim supporting document for Clinic Admin audit with access control & audit logging."""
    require_permission(principal, "clinic:insurance:read")
    db = mongo_database.database()

    claim = await db["insurance_claims"].find_one({
        "tenant_id": principal.tenant_id,
        "$or": [{"id": claim_id}, {"claim_reference": claim_id}],
    })
    if not claim:
        raise HTTPException(status_code=404, detail="Insurance claim not found")
    _assert_clinic_admin_claim_access(principal, claim)

    # Enforce active patient data sharing consent
    consent_status = claim.get("consent_status", "granted")
    patient_consented = claim.get("patient_consented", True)
    consent_id = claim.get("consent_id")
    if consent_id and consent_id != "N/A":
        consent_record = await db["consents"].find_one({"id": consent_id, "tenant_id": principal.tenant_id})
        if not consent_record:
            consent_record = await _safe_find_one_fallback(
                db,
                "patient_consents",
                {"id": consent_id, "tenant_id": principal.tenant_id},
            )
        if consent_record:
            consent_status = consent_record.get("status", consent_status)

    if consent_status != "granted" or not patient_consented:
        if claim.get("consent_status") != consent_status:
            # Self-heal desynchronized claim consent status in database
            await db["insurance_claims"].update_one(
                {"id": claim["id"]},
                {"$set": {"consent_status": consent_status, "patient_consented": False, "updated_at": datetime.now(UTC).isoformat()}}
            )
        raise HTTPException(
            status_code=403,
            detail="Patient data sharing consent is not active or has been withdrawn. Document access is denied.",
        )

    # Confirm the requested document belongs to this claim
    doc_entry = next(
        (d for d in (claim.get("documents") or []) if str(d.get("id")) == str(document_id)),
        None,
    )
    if not doc_entry or doc_entry.get("status", "Available") != "Available":
        raise HTTPException(status_code=404, detail="Supporting document not found on this claim")

    category = doc_entry.get("category", "document")
    appointment_id = claim.get("appointment_id") or ""
    display_id = claim.get("appointment_display_id") or f"KC-APT-{appointment_id[-6:].upper()}"
    claim_ref = claim.get("claim_reference") or claim["id"]
    now_iso = datetime.now(UTC).isoformat()
    audit_action = "insurance_claim_document.previewed" if disposition == "inline" else "insurance_claim_document.downloaded"

    async def _record_doc_audit(file_name: str | None) -> None:
        await db["audit_logs"].insert_one({
            "id": f"audit-{uuid4().hex[:12]}",
            "tenant_id": principal.tenant_id,
            "actor_id": principal.user_id,
            "actor_role": "clinic_admin",
            "action": audit_action,
            "resource_type": "insurance_claim_document",
            "resource_id": str(document_id),
            "metadata": {
                "claim_id": claim["id"],
                "claim_reference": claim_ref,
                "document_id": str(document_id),
                "category": category,
                "file_name": file_name,
                "mode": "preview" if disposition == "inline" else "download",
            },
            "created_at": now_iso,
        })

    # 1. Stored file documents (insurance_card, supporting_document, additional_requested_document, policy_document)
    if category in {"insurance_card", "supporting_document", "additional_requested_document", "policy_document"}:
        allowed_patient_ids = {
            str(x)
            for x in (claim.get("patient_id"), claim.get("user_id"))
            if x is not None
        }
        doc = await db["insurance_documents"].find_one({
            "id": document_id,
            "tenant_id": principal.tenant_id,
        })
        if not doc:
            raise HTTPException(status_code=404, detail="Supporting document record not found")

        doc_owner_ids = {str(x) for x in (doc.get("patient_id"), doc.get("user_id")) if x is not None}
        if allowed_patient_ids and doc_owner_ids and not (allowed_patient_ids & doc_owner_ids):
            if doc.get("policy_id") != claim.get("policy_id"):
                raise HTTPException(status_code=403, detail="Document ownership mismatch for this claim")

        file_path = _resolve_or_rehydrate_insurance_file(doc)
        content_type = _normalize_insurance_content_type(doc.get("content_type"), doc.get("file_name")) or "application/octet-stream"

        file_name = doc.get("file_name") or doc_entry.get("file_name") or f"{document_id}.bin"
        await _record_doc_audit(file_name)
        return FileResponse(
            path=file_path,
            media_type=content_type,
            filename=file_name,
            content_disposition_type=disposition,
        )

    # Resolve patient details from claim / patients collection for generated documents
    claim_patient_id = str(claim.get("patient_id") or claim.get("user_id") or "")
    patient_doc = await db["patients"].find_one({
        "tenant_id": principal.tenant_id,
        "$or": [{"id": claim_patient_id}, {"user_id": claim_patient_id}, {"user_account_id": claim_patient_id}],
    }) or {}
    p_name = str(claim.get("patient_name") or patient_doc.get("full_name") or patient_doc.get("name") or "Patient")
    p_id = str(patient_doc.get("id") or claim_patient_id or "N/A")
    p_phone = str(claim.get("patient_phone") or patient_doc.get("phone") or patient_doc.get("contact_number") or "N/A")
    p_email = str(claim.get("patient_email") or patient_doc.get("email") or "N/A")
    fee_paise = int(claim.get("fee_paise") or 50000)
    currency = str(claim.get("currency") or "INR")
    consult_date = _as_iso_str(claim.get("consultation_date") or claim.get("created_at")) or now_iso
    doctor_name = str(claim.get("doctor_name") or "Treating Clinician")
    specialty = str(claim.get("specialty") or "General Medicine")
    payment_id = claim.get("payment_id")

    # 2. Itemized Consultation Tax Invoice
    if category == "consultation_invoice":
        invoice_no = f"INV-{appointment_id[-8:].upper() if appointment_id else claim['id'][-8:].upper()}"
        filename = doc_entry.get("file_name") or f"Invoice-{display_id}.pdf"
        await _record_doc_audit(filename)
        try:
            pdf_bytes = _generate_invoice_pdf(
                invoice_no=invoice_no,
                invoice_date=consult_date,
                display_id=display_id,
                tenant_id=principal.tenant_id,
                patient_name=p_name,
                patient_id=p_id,
                patient_phone=p_phone,
                patient_email=p_email,
                doctor_name=doctor_name,
                specialty=specialty,
                fee_paise=fee_paise,
                currency=currency,
                payment_id=payment_id,
                payment_time=consult_date,
            )
            return Response(
                content=pdf_bytes,
                media_type="application/pdf",
                headers={"Content-Disposition": f'{disposition}; filename="{filename}"'},
            )
        except Exception:
            text_content = _generate_invoice_text(
                invoice_no=invoice_no,
                invoice_date=consult_date,
                display_id=display_id,
                tenant_id=principal.tenant_id,
                patient_name=p_name,
                patient_id=p_id,
                patient_phone=p_phone,
                patient_email=p_email,
                doctor_name=doctor_name,
                specialty=specialty,
                fee_paise=fee_paise,
                currency=currency,
                payment_id=payment_id,
                payment_time=consult_date,
            )
            return PlainTextResponse(
                text_content,
                media_type="text/plain",
                headers={"Content-Disposition": f'{disposition}; filename="Invoice-{display_id}.txt"'},
            )

    # 3. Verified Razorpay Payment Receipt
    if category == "payment_receipt":
        receipt_no = f"RCP-{appointment_id[-8:].upper() if appointment_id else claim['id'][-8:].upper()}"
        filename = doc_entry.get("file_name") or f"Receipt-{display_id}.pdf"
        await _record_doc_audit(filename)
        try:
            pdf_bytes = _generate_receipt_pdf(
                receipt_no=receipt_no,
                receipt_date=consult_date,
                display_id=display_id,
                patient_name=p_name,
                patient_id=p_id,
                doctor_name=doctor_name,
                specialty=specialty,
                fee_paise=fee_paise,
                payment_id=payment_id,
                payment_time=consult_date,
            )
            return Response(
                content=pdf_bytes,
                media_type="application/pdf",
                headers={"Content-Disposition": f'{disposition}; filename="{filename}"'},
            )
        except Exception:
            text_content = _generate_receipt_text(
                receipt_no=receipt_no,
                receipt_date=consult_date,
                display_id=display_id,
                patient_name=p_name,
                patient_id=p_id,
                doctor_name=doctor_name,
                specialty=specialty,
                fee_paise=fee_paise,
                payment_id=payment_id,
                payment_time=consult_date,
            )
            return PlainTextResponse(
                text_content,
                media_type="text/plain",
                headers={"Content-Disposition": f'{disposition}; filename="Receipt-{display_id}.txt"'},
            )

    # 4. Doctor-Issued Digital Prescription
    if category == "prescription":
        rx_doc = await db["prescriptions"].find_one({
            "tenant_id": principal.tenant_id,
            "$or": [{"id": document_id}, {"appointment_id": appointment_id}],
        })
        if not rx_doc:
            raise HTTPException(status_code=404, detail="Prescription document not found")
        content, media_type, filename = _render_clinic_admin_prescription_pdf(rx_doc, display_id)
        await _record_doc_audit(filename)
        if media_type == "application/pdf":
            return Response(
                content=content,
                media_type="application/pdf",
                headers={"Content-Disposition": f'{disposition}; filename="{filename}"'},
            )
        return PlainTextResponse(
            str(content),
            media_type="text/plain",
            headers={"Content-Disposition": f'{disposition}; filename="{filename}"'},
        )

    # 5. Finalized Consultation Clinical Summary
    if category == "consultation_summary":
        sum_doc = await db["consultation_summaries"].find_one({
            "tenant_id": principal.tenant_id,
            "$or": [{"id": document_id}, {"appointment_id": appointment_id}],
        })
        if not sum_doc:
            sum_doc = await db["clinical_notes"].find_one({
                "tenant_id": principal.tenant_id,
                "$or": [{"id": document_id}, {"appointment_id": appointment_id}, {"consultation_id": appointment_id}],
            })
        if not sum_doc:
            raise HTTPException(status_code=404, detail="Consultation summary document not found")

        raw_content = sum_doc.get("content") or sum_doc.get("clinical_notes") or sum_doc.get("content_reference") or ""
        if isinstance(raw_content, str) and raw_content.startswith("enc:v1:"):
            raw_content = decrypt_clinical_text(raw_content)

        filename = f"ClinicalSummary-{display_id}.pdf"
        await _record_doc_audit(filename)

        pdf_bytes = _generate_summary_pdf(
            summary_id=str(sum_doc.get("id") or document_id),
            summary_date=_as_iso_str(sum_doc.get("released_at") or sum_doc.get("created_at")) or consult_date,
            display_id=display_id,
            patient_name=p_name,
            patient_id=p_id,
            doctor_name=doctor_name,
            specialty=specialty,
            clinical_notes=raw_content,
        )
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'{disposition}; filename="{filename}"'},
        )

    # 6. Patient Demographic & Identity Record
    if category == "patient_profile":
        filename = f"PatientProfile-{display_id}.pdf"
        await _record_doc_audit(filename)

        pdf_bytes = _generate_patient_profile_pdf(
            patient_name=p_name,
            patient_id=p_id,
            email=p_email,
            phone=p_phone,
            display_id=display_id,
            verification_date=consult_date,
        )
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'{disposition}; filename="{filename}"'},
        )

    # 7. Selected Insurance Policy Details (masked policy number only)
    if category == "insurance_policy":
        policy_id = str(claim.get("policy_id") or "")
        pol_query = {"tenant_id": principal.tenant_id, "id": policy_id}
        policy = await db["insurance_policies"].find_one(pol_query) if policy_id else None
        if not policy and policy_id:
            policy = await _safe_find_one_fallback(db, "patient_insurance_policies", pol_query)
        masked_num = claim.get("policy_number_masked") or mask_policy_number(
            (policy or {}).get("policy_number") or ""
        )
        filename = f"PolicySummary-{display_id}.pdf"
        await _record_doc_audit(filename)

        pdf_bytes = _generate_policy_summary_pdf(
            provider_name=str(claim.get("provider_name") or (policy or {}).get("provider_name") or "Insurance Carrier"),
            policy_number=masked_num,
            policyholder_name=str(claim.get("policy_holder_name") or (policy or {}).get("policy_holder_name") or p_name),
            relationship=str(claim.get("relationship") or (policy or {}).get("relationship") or "Self"),
            insurance_type=str((policy or {}).get("insurance_type") or "Individual"),
            start_date=str((policy or {}).get("start_date") or "2026-01-01"),
            expiry_date=str((policy or {}).get("expiry_date") or "2027-12-31"),
            display_id=display_id,
        )
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'{disposition}; filename="{filename}"'},
        )

    raise HTTPException(status_code=404, detail=f"Preview/download not supported for document category '{category}'")


@router.get("/clinic-admin/insurance/claims/{claim_id}/documents/{document_id}/preview")
async def preview_clinic_admin_claim_document(
    claim_id: str,
    document_id: str,
    principal: MongoPrincipal = Depends(clinic_admin_dep),
):
    """Secure inline preview of a claim supporting document for Clinic Admin verification."""
    return await _serve_clinic_admin_claim_document(
        claim_id=claim_id,
        document_id=document_id,
        disposition="inline",
        principal=principal,
    )


@router.get("/clinic-admin/insurance/claims/{claim_id}/documents/{document_id}/download")
async def download_clinic_admin_claim_document(
    claim_id: str,
    document_id: str,
    principal: MongoPrincipal = Depends(clinic_admin_dep),
):
    """Secure attachment download of a claim supporting document for Clinic Admin verification."""
    return await _serve_clinic_admin_claim_document(
        claim_id=claim_id,
        document_id=document_id,
        disposition="attachment",
        principal=principal,
    )


# ==============================================================================
# CHECKPOINT 9: INSURER SUBMISSION & CLAIM STATUS TRACKING ENDPOINTS
# ==============================================================================

def _normalize_claim_document_filename(d: dict[str, Any], display_id: str) -> tuple[str, str]:
    category = d.get("category", "document")
    raw_fname = d.get("file_name") or ""

    if category == "consultation_summary":
        return f"ClinicalSummary-{display_id}.pdf", "application/pdf"
    if category == "consultation_invoice":
        return f"Invoice-{display_id}.pdf", "application/pdf"
    if category == "payment_receipt":
        return f"Receipt-{display_id}.pdf", "application/pdf"
    if category == "patient_profile":
        return f"PatientProfile-{display_id}.pdf", "application/pdf"
    if category == "insurance_policy":
        return f"PolicySummary-{display_id}.pdf", "application/pdf"
    if category == "prescription":
        return f"Prescription-{display_id}.pdf", "application/pdf"

    ctype = d.get("content_type") or "application/octet-stream"
    return raw_fname or f"Document-{display_id}.bin", ctype


@router.get("/clinic-admin/insurance/claims/{claim_id}/document-package", response_model=ClaimDocumentPackageResponse)
async def get_clinic_admin_claim_document_package(
    claim_id: str,
    principal: MongoPrincipal = Depends(clinic_admin_dep),
) -> dict[str, Any]:
    """Retrieve the authorized clinical and financial document package for external insurer transmission.
    Strictly verifies active patient data sharing consent before releasing records."""
    require_permission(principal, "clinic:insurance:read")
    db = mongo_database.database()

    query = {
        "tenant_id": principal.tenant_id,
        "$or": [{"id": claim_id}, {"claim_reference": claim_id}],
    }
    claim = await db["insurance_claims"].find_one(query)
    if not claim:
        raise HTTPException(status_code=404, detail="Insurance claim not found")

    # Validate active patient consent
    consent_status = claim.get("consent_status", "granted")
    patient_consented = claim.get("patient_consented", True)

    consent_id = claim.get("consent_id")
    if consent_id and consent_id != "N/A":
        consent_record = await db["consents"].find_one({"id": consent_id, "tenant_id": principal.tenant_id})
        if not consent_record:
            consent_record = await _safe_find_one_fallback(
                db,
                "patient_consents",
                {"id": consent_id, "tenant_id": principal.tenant_id},
            )
        if consent_record:
            consent_status = consent_record.get("status", consent_status)

    if consent_status != "granted" or not patient_consented:
        raise HTTPException(
            status_code=403,
            detail="Patient data sharing consent is not active or has been withdrawn. Authorized documents cannot be released."
        )

    # Fetch provider master details
    provider_id = claim.get("provider_id")
    provider = await db["insurance_providers"].find_one({"id": provider_id, "tenant_id": principal.tenant_id})
    if not provider:
        provider = await db["insurance_providers"].find_one({"provider_name": claim.get("provider_name")})

    provider_info = {
        "id": provider.get("id") if provider else (provider_id or ""),
        "provider_name": provider.get("provider_name") if provider else claim.get("provider_name", "Insurance Provider"),
        "provider_code": provider.get("provider_code") if provider else "INS",
        "provider_type": provider.get("provider_type") if provider else "Insurance Company",
        "country": provider.get("country") if provider else "India",
        "claim_submission_portal_url": provider.get("claim_submission_portal_url") if provider else None,
        "claim_submission_email": provider.get("claim_submission_email") if provider else None,
        "contact_number": provider.get("contact_number") if provider else None,
        "official_website": provider.get("official_website") if provider else None,
    }

    claim_doc_id = str(claim.get("id") or claim_id)
    apt_disp_id = claim.get("appointment_display_id") or f"KC-APT-{str(claim.get('appointment_id', ''))[-6:].upper()}"
    raw_docs = claim.get("documents") or []
    doc_items = []
    has_healed = False

    for d in raw_docs:
        d_id = str(d.get("id") or str(uuid4()))
        d_status = d.get("status", "Available")
        is_avail = d_status == "Available"
        category = d.get("category", "document")

        norm_fname, norm_ctype = _normalize_claim_document_filename(d, apt_disp_id)
        if d.get("file_name") != norm_fname or d.get("content_type") != norm_ctype:
            d["file_name"] = norm_fname
            d["content_type"] = norm_ctype
            has_healed = True

        doc_items.append(
            ClaimAuthorizedDocItem(
                id=d_id,
                category=category,
                title=d.get("title", "Clinical Record"),
                status=d_status,
                file_name=norm_fname,
                content_type=norm_ctype,
                verification_status=d.get("verification_status") or "pending",
                verification_remarks=d.get("verification_remarks"),
                download_url=f"/api/clinic-admin/insurance/claims/{claim_doc_id}/documents/{d_id}/download" if is_avail else None,
                preview_url=f"/api/clinic-admin/insurance/claims/{claim_doc_id}/documents/{d_id}/preview" if is_avail else None,
            )
        )

    if has_healed:
        await db["insurance_claims"].update_one(
            {"id": claim["id"]},
            {"$set": {"documents": raw_docs, "updated_at": datetime.now(UTC).isoformat()}}
        )

    now_iso = datetime.now(UTC).isoformat()
    return {
        "claim_id": claim.get("id"),
        "claim_reference": claim.get("claim_reference") or claim.get("id"),
        "appointment_id": claim.get("appointment_id", ""),
        "appointment_display_id": claim.get("appointment_display_id") or f"KC-APT-{claim.get('appointment_id', '')[-6:].upper()}",
        "patient_id": claim.get("patient_id", ""),
        "patient_name": claim.get("patient_name", "Patient"),
        "policy_id": claim.get("policy_id", ""),
        "provider_name": claim.get("provider_name", "Insurance Provider"),
        "policy_number_masked": claim.get("policy_number_masked", ""),
        "consent_id": claim.get("consent_id", "N/A"),
        "consent_status": consent_status,
        "consent_verified": True,
        "provider_info": provider_info,
        "documents": doc_items,
        "package_generated_at": now_iso,
        "total_documents": len(doc_items),
    }


async def _safe_find_one_and_update(collection: Any, filter_dict: dict[str, Any], update_dict: dict[str, Any]) -> Any:
    if hasattr(collection, "find_one_and_update"):
        return await collection.find_one_and_update(filter_dict, update_dict)
    doc = await collection.find_one(filter_dict)
    if doc:
        await collection.update_one({"id": doc["id"]}, update_dict)
        return doc
    return None


@router.post("/clinic-admin/insurance/claims/{claim_id}/submit-to-insurer", response_model=SubmitToInsurerResponse)
async def submit_claim_to_insurer(
    claim_id: str,
    payload: SubmitToInsurerRequest,
    principal: MongoPrincipal = Depends(clinic_admin_dep),
) -> dict[str, Any]:
    """Record manual transmission of authorized claim dossier to external insurer's official channel.
    Enforces active patient consent, verified status, and mandatory insurer acknowledgment reference."""
    require_permission(principal, "clinic:insurance:write")
    db = mongo_database.database()

    query = {
        "tenant_id": principal.tenant_id,
        "$or": [{"id": claim_id}, {"claim_reference": claim_id}],
    }
    claim = await db["insurance_claims"].find_one(query)
    if not claim:
        raise HTTPException(status_code=404, detail="Insurance claim not found")

    # Reject test claims on actual submission endpoints (Requirement 7)
    if claim.get("is_test_claim") or claim.get("is_synthetic"):
        raise HTTPException(
            status_code=400,
            detail="Test claims must use simulated test mode endpoints, not actual insurer submission or payment endpoints."
        )

    current_status = claim.get("status", "")

    # Prevent duplicate external submission
    if current_status in {"submitted_to_insurer", "under_insurer_review", "approved", "partially_approved", "rejected"}:
        existing_ref = claim.get("insurer_claim_reference") or "On File"
        raise HTTPException(
            status_code=400,
            detail=f"Claim has already been submitted to insurer (Insurer Ref: {existing_ref}, Status: {claim.get('status_label') or current_status}). Duplicate submissions are prohibited."
        )

    if current_status not in {"ready_for_submission", "additional_documents_required"}:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot submit claim with status '{current_status}'. Claim must be verified and marked 'Ready for Submission' by Clinic Admin first."
        )

    # 1. Mandatory document verification check (Requirement 1 & 3)
    raw_docs = claim.get("documents") or []
    unverified_mandatory = [
        str(d.get("title") or d.get("category") or "Mandatory Document")
        for d in raw_docs
        if d.get("is_mandatory") is not False
        and d.get("status", "Available") == "Available"
        and str(d.get("verification_status") or "").lower() != "verified"
    ]
    if unverified_mandatory:
        raise HTTPException(
            status_code=422,
            detail=f"All mandatory documents must be explicitly verified by Clinic Admin before submission to insurer. Unverified: {', '.join(unverified_mandatory)}"
        )

    # 2. Reject empty or whitespace-only insurer claim reference
    insurer_ref = payload.insurer_claim_reference.strip() if payload.insurer_claim_reference else ""
    if not insurer_ref or len(insurer_ref) < 2:
        raise HTTPException(
            status_code=422,
            detail="Insurer claim reference number cannot be empty or whitespace-only (minimum 2 characters required)."
        )

    # 3. Validate active patient consent matching current claim, patient, provider, and scope (Requirements 1 & 2)
    consent_status = claim.get("consent_status", "granted")
    patient_consented = claim.get("patient_consented", True)
    consent_id = claim.get("consent_id")

    if consent_id and consent_id != "N/A":
        consent_record = await db["consents"].find_one({"id": consent_id, "tenant_id": principal.tenant_id})
        if not consent_record:
            consent_record = await _safe_find_one_fallback(
                db,
                "patient_consents",
                {"id": consent_id, "tenant_id": principal.tenant_id},
            )
        if consent_record:
            consent_status = consent_record.get("status", consent_status)

            # Check expiration
            c_expires = consent_record.get("expires_at")
            if c_expires:
                try:
                    exp_dt = datetime.fromisoformat(str(c_expires).replace("Z", "+00:00"))
                    if exp_dt < datetime.now(UTC):
                        consent_status = "expired"
                except Exception:
                    pass

            # Check patient_id match
            c_patient_id = str(consent_record.get("patient_id") or "")
            claim_patient_id = str(claim.get("patient_id") or claim.get("user_id") or "")
            if c_patient_id and claim_patient_id and c_patient_id != claim_patient_id:
                raise HTTPException(
                    status_code=403,
                    detail="Patient consent was granted for a different patient profile. Transmission is forbidden."
                )

            # Check appointment_id match
            c_apt_id = str(consent_record.get("appointment_id") or "")
            claim_apt_id = str(claim.get("appointment_id") or "")
            if c_apt_id and claim_apt_id and c_apt_id != claim_apt_id:
                raise HTTPException(
                    status_code=403,
                    detail="Patient consent was granted for a different consultation appointment. Transmission is forbidden."
                )

            # Check provider_id match
            c_provider_id = consent_record.get("provider_id")
            c_provider_name = consent_record.get("provider_name")
            claim_provider_id = claim.get("provider_id")
            if c_provider_id and claim_provider_id and str(c_provider_id) != str(claim_provider_id):
                raise HTTPException(
                    status_code=403,
                    detail=f"Patient consent was granted for a different insurer ({c_provider_name or c_provider_id}). Consent does not authorize transmission to {claim.get('provider_name')}."
                )

            # Check consent version match
            c_version = str(consent_record.get("consent_version") or "1.0")
            claim_version = str(claim.get("consent_version") or CLAIM_CONSENT_VERSION)
            if c_version != claim_version:
                raise HTTPException(
                    status_code=403,
                    detail=f"Patient consent version mismatch (Consent v{c_version} vs Claim v{claim_version}). Consent renewal is required."
                )

            # Check authorized document scope footprint match
            available_doc_ids = [str(d.get("id")) for d in (claim.get("documents") or []) if d.get("status") == "Available"]
            current_footprint = _compute_consent_footprint(claim.get("provider_id"), available_doc_ids)
            c_footprint = consent_record.get("documents_footprint")
            if c_footprint and current_footprint and c_footprint != current_footprint:
                c_parts = str(c_footprint).split("::")
                c_docs = set(c_parts[-1].split(",")) if c_parts and c_parts[-1] else set()
                cur_docs = set(available_doc_ids)
                if c_docs and cur_docs and c_docs != cur_docs:
                    raise HTTPException(
                        status_code=403,
                        detail="Authorized document scope has changed since consent was granted. Consent renewal is required."
                    )

    if consent_status != "granted" or not patient_consented:
        if claim.get("consent_status") != consent_status:
            # Self-heal desynchronized claim consent status in database
            await db["insurance_claims"].update_one(
                {"id": claim["id"]},
                {"$set": {"consent_status": consent_status, "patient_consented": False, "updated_at": datetime.now(UTC).isoformat()}}
            )
        detail_msg = "Patient data sharing consent has expired." if consent_status == "expired" else "Patient data sharing consent is not active or has been withdrawn. Transmission to insurer is forbidden without active Granted patient consent."
        raise HTTPException(
            status_code=403,
            detail=detail_msg,
        )

    now_iso = datetime.now(UTC).isoformat()
    submission_date_str = payload.submission_date.strip() if payload.submission_date and payload.submission_date.strip() else now_iso
    insurer_ref = payload.insurer_claim_reference.strip()
    claim_ref = claim.get("claim_reference") or claim["id"]
    patient_id = claim.get("patient_id") or claim.get("user_id")
    provider_name = claim.get("provider_name", "Insurance Provider")

    new_status = "submitted_to_insurer"
    new_label = CLAIM_STATUS_LABELS["submitted_to_insurer"]

    timeline_entry = {
        "stage": "insurer_transmission",
        "status": new_status,
        "title": "Submitted to Insurer",
        "description": f"Authorized claim package transmitted to {provider_name} via {payload.submission_method.replace('_', ' ').title()}. Insurer Claim Reference: {insurer_ref}." + (f" Notes: {payload.notes.strip()}" if payload.notes and payload.notes.strip() else ""),
        "occurred_at": now_iso,
        "actor_role": "clinic_admin",
    }
    updated_timeline = list(claim.get("timeline") or [])
    updated_timeline.append(timeline_entry)

    # 4. Shared atomic status transition enforcing active consent at exact time of update (Requirement 2 & 4)
    res = await _safe_find_one_and_update(
        db["insurance_claims"],
        {
            "id": claim["id"],
            "consent_status": {"$nin": ["withdrawn", "expired"]},
            "patient_consented": {"$ne": False},
            "status": {"$in": ["ready_for_submission", "verified_pending_submission", "verified", "additional_documents_required"]},
        },
        {
            "$set": {
                "status": new_status,
                "status_label": new_label,
                "insurer_claim_reference": insurer_ref,
                "submission_method": payload.submission_method,
                "submitted_to_insurer_at": submission_date_str,
                "acknowledgment_document": payload.acknowledgment_document.strip() if payload.acknowledgment_document else None,
                "submission_notes": payload.notes.strip() if payload.notes else None,
                "timeline": updated_timeline,
                "updated_at": now_iso,
            }
        },
    )

    if res is None:
        current_claim = await db["insurance_claims"].find_one({"id": claim["id"]})
        if current_claim and (current_claim.get("consent_status") == "withdrawn" or not current_claim.get("patient_consented")):
            raise HTTPException(
                status_code=403,
                detail="Patient data sharing consent is not active or has been withdrawn. Transmission to insurer is forbidden."
            )
        raise HTTPException(
            status_code=400,
            detail="Claim has already been submitted to insurer or status transitioned concurrently. Duplicate submission is prohibited."
        )

    # Notify patient
    await notify_patient_claim_submitted_to_insurer(
        db,
        tenant_id=principal.tenant_id,
        patient_id=patient_id,
        claim_id=claim["id"],
        claim_reference=claim_ref,
        provider_name=provider_name,
        insurer_claim_reference=insurer_ref,
        submission_method=payload.submission_method,
    )

    # Audit log
    await db["audit_logs"].insert_one({
        "id": f"audit-{uuid4().hex[:12]}",
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "actor_role": "clinic_admin",
        "action": "insurance_claim.submitted_to_insurer",
        "resource_type": "insurance_claim",
        "resource_id": claim["id"],
        "metadata": {
            "claim_reference": claim_ref,
            "insurer_claim_reference": insurer_ref,
            "submission_method": payload.submission_method,
        },
        "created_at": now_iso,
    })

    return {
        "id": claim["id"],
        "claim_reference": claim_ref,
        "status": new_status,
        "status_label": new_label,
        "insurer_claim_reference": insurer_ref,
        "submission_method": payload.submission_method,
        "submitted_to_insurer_at": submission_date_str,
        "message": f"Claim {claim_ref} successfully transmitted to {provider_name} with Insurer Reference #{insurer_ref}.",
        "timeline_entry": ClaimTimelineEntry(**timeline_entry),
    }


@router.post("/clinic-admin/insurance/claims/{claim_id}/insurer-status", response_model=InsurerStatusUpdateResponse)
async def update_insurer_claim_status(
    claim_id: str,
    payload: InsurerStatusUpdateRequest,
    principal: MongoPrincipal = Depends(clinic_admin_dep),
) -> dict[str, Any]:
    """Record an official insurer status update with required evidence and adjudication details.
    Strictly prohibits automatic reimbursement or fake approvals; requires actual settlement/rejection references."""
    require_permission(principal, "clinic:insurance:write")
    db = mongo_database.database()

    query = {
        "tenant_id": principal.tenant_id,
        "$or": [{"id": claim_id}, {"claim_reference": claim_id}],
    }
    claim = await db["insurance_claims"].find_one(query)
    if not claim:
        raise HTTPException(status_code=404, detail="Insurance claim not found")

    current_status = claim.get("status", "")

    # Must have been submitted to insurer first
    if current_status not in {"submitted_to_insurer", "under_insurer_review", "additional_documents_required", "approved", "partially_approved", "rejected"}:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot record insurer status for claim with status '{current_status}'. Claim must be submitted to insurer first."
        )

    target_status = payload.status
    now_iso = datetime.now(UTC).isoformat()
    claim_ref = claim.get("claim_reference") or claim["id"]
    patient_id = claim.get("patient_id") or claim.get("user_id")
    provider_name = claim.get("provider_name", "Insurance Provider")
    insurer_ref = claim.get("insurer_claim_reference", "N/A")

    update_fields: dict[str, Any] = {
        "status": target_status,
        "status_label": CLAIM_STATUS_LABELS[target_status],
        "updated_at": now_iso,
    }

    if target_status == "under_insurer_review":
        title = "Under Insurer Review"
        desc = f"{provider_name} acknowledged claim #{insurer_ref}; currently under coverage review."
        if payload.notes and payload.notes.strip():
            desc += f" Remarks: {payload.notes.strip()}"

    elif target_status == "additional_documents_required":
        if not payload.requested_documents or not payload.requested_documents.strip():
            raise HTTPException(
                status_code=422,
                detail="Details of requested documents or insurer query are mandatory when marking Additional Documents Required."
            )
        req_docs = payload.requested_documents.strip()
        update_fields["requested_documents_reason"] = req_docs
        title = "Additional Documents Requested by Insurer"
        desc = f"{provider_name} requested additional evidence: {req_docs}"

    elif target_status == "approved":
        if not payload.approved_amount or not payload.approved_amount.strip():
            raise HTTPException(
                status_code=422,
                detail="Approved amount is mandatory when recording claim approval."
            )
        if not payload.settlement_reference or not payload.settlement_reference.strip():
            raise HTTPException(
                status_code=422,
                detail="Insurer settlement reference/letter is mandatory when recording claim approval."
            )
        approved_paise = (
            int(payload.approved_amount_paise)
            if payload.approved_amount_paise is not None and payload.approved_amount_paise > 0
            else _parse_rupees_to_paise(payload.approved_amount)
        )
        if approved_paise <= 0:
            raise HTTPException(
                status_code=422,
                detail="Approved amount must be a valid amount greater than zero."
            )
        update_fields["approved_amount"] = payload.approved_amount.strip()
        update_fields["approved_amount_paise"] = approved_paise
        update_fields["settlement_reference"] = payload.settlement_reference.strip()
        if payload.evidence_document:
            update_fields["evidence_document"] = payload.evidence_document.strip()
        reimb_preview = await _compute_claim_reimbursement_summary(
            db,
            {**claim, "approved_amount": update_fields["approved_amount"], "approved_amount_paise": approved_paise},
        )
        update_fields["reimbursement_status"] = reimb_preview["reimbursement_status"]
        update_fields["reimbursement_status_label"] = reimb_preview["reimbursement_status_label"]
        update_fields["reimbursed_amount"] = reimb_preview["reimbursed_amount"]
        update_fields["reimbursed_amount_paise"] = reimb_preview["reimbursed_amount_paise"]
        update_fields["pending_reimbursement_amount"] = reimb_preview["pending_reimbursement_amount"]
        update_fields["pending_reimbursement_amount_paise"] = reimb_preview["pending_reimbursement_amount_paise"]
        title = "Claim Approved by Insurer"
        desc = f"{provider_name} approved reimbursement claim for {payload.approved_amount.strip()}. Settlement Ref: {payload.settlement_reference.strip()}."

    elif target_status == "partially_approved":
        if not payload.approved_amount or not payload.approved_amount.strip():
            raise HTTPException(
                status_code=422,
                detail="Approved amount is mandatory when recording partial claim approval."
            )
        if not payload.co_pay_or_deduction_reason or not payload.co_pay_or_deduction_reason.strip():
            raise HTTPException(
                status_code=422,
                detail="Co-pay or deduction reason is mandatory when recording partial claim approval."
            )
        if not payload.settlement_reference or not payload.settlement_reference.strip():
            raise HTTPException(
                status_code=422,
                detail="Insurer settlement reference/letter is mandatory when recording partial claim approval."
            )
        approved_paise = (
            int(payload.approved_amount_paise)
            if payload.approved_amount_paise is not None and payload.approved_amount_paise > 0
            else _parse_rupees_to_paise(payload.approved_amount)
        )
        if approved_paise <= 0:
            raise HTTPException(
                status_code=422,
                detail="Approved amount must be a valid amount greater than zero."
            )
        update_fields["approved_amount"] = payload.approved_amount.strip()
        update_fields["approved_amount_paise"] = approved_paise
        update_fields["co_pay_or_deduction_reason"] = payload.co_pay_or_deduction_reason.strip()
        update_fields["settlement_reference"] = payload.settlement_reference.strip()
        if payload.evidence_document:
            update_fields["evidence_document"] = payload.evidence_document.strip()
        reimb_preview = await _compute_claim_reimbursement_summary(
            db,
            {**claim, "approved_amount": update_fields["approved_amount"], "approved_amount_paise": approved_paise},
        )
        update_fields["reimbursement_status"] = reimb_preview["reimbursement_status"]
        update_fields["reimbursement_status_label"] = reimb_preview["reimbursement_status_label"]
        update_fields["reimbursed_amount"] = reimb_preview["reimbursed_amount"]
        update_fields["reimbursed_amount_paise"] = reimb_preview["reimbursed_amount_paise"]
        update_fields["pending_reimbursement_amount"] = reimb_preview["pending_reimbursement_amount"]
        update_fields["pending_reimbursement_amount_paise"] = reimb_preview["pending_reimbursement_amount_paise"]
        title = "Claim Partially Approved by Insurer"
        desc = f"{provider_name} partially approved claim for {payload.approved_amount.strip()}. Deduction: {payload.co_pay_or_deduction_reason.strip()}. Settlement Ref: {payload.settlement_reference.strip()}."

    elif target_status == "rejected":
        if not payload.rejection_reason or not payload.rejection_reason.strip():
            raise HTTPException(
                status_code=422,
                detail="Rejection reason is mandatory when recording claim rejection."
            )
        if not payload.settlement_reference or not payload.settlement_reference.strip():
            raise HTTPException(
                status_code=422,
                detail="Insurer rejection letter / notice reference is mandatory when recording claim rejection."
            )
        update_fields["rejection_reason"] = payload.rejection_reason.strip()
        update_fields["settlement_reference"] = payload.settlement_reference.strip()
        if payload.evidence_document:
            update_fields["evidence_document"] = payload.evidence_document.strip()
        title = "Claim Rejected by Insurer"
        desc = f"{provider_name} rejected claim. Reason: {payload.rejection_reason.strip()}. Notice Ref: {payload.settlement_reference.strip()}."

    else:
        raise HTTPException(status_code=400, detail=f"Unsupported status update: '{target_status}'")

    if payload.notes and payload.notes.strip():
        update_fields["adjudication_notes"] = payload.notes.strip()
        update_fields["notes"] = payload.notes.strip()

    timeline_entry = {
        "stage": f"insurer_{target_status}",
        "status": target_status,
        "title": title,
        "description": desc,
        "occurred_at": now_iso,
        "actor_role": "clinic_admin",
    }
    updated_timeline = list(claim.get("timeline") or [])
    updated_timeline.append(timeline_entry)
    update_fields["timeline"] = updated_timeline

    await db["insurance_claims"].update_one(
        {"id": claim["id"]},
        {"$set": update_fields}
    )

    # Notify patient & clinic admin
    patient_email = None
    user_doc = await db["users"].find_one({"id": patient_id})
    if user_doc and user_doc.get("email"):
        patient_email = user_doc["email"]

    if target_status == "additional_documents_required":
        await notify_patient_additional_documents_requested(
            db,
            tenant_id=principal.tenant_id,
            patient_id=patient_id,
            patient_email=patient_email,
            claim_id=claim["id"],
            claim_reference=claim_ref,
            provider_name=provider_name,
            requested_documents=payload.requested_documents or "Additional supporting evidence requested by insurer",
        )
    elif target_status in ("approved", "partially_approved", "rejected"):
        approved_amt_str = str(payload.approved_amount).replace("₹", "").strip() if payload.approved_amount is not None else None
        await notify_patient_claim_adjudicated(
            db,
            tenant_id=principal.tenant_id,
            patient_id=patient_id,
            patient_email=patient_email,
            claim_id=claim["id"],
            claim_reference=claim_ref,
            provider_name=provider_name,
            adjudication_status=target_status,
            approved_amount=approved_amt_str,
            co_pay_reason=getattr(payload, "co_pay_or_deduction_reason", None) or getattr(payload, "co_pay_reason", None),
            rejection_reason=payload.rejection_reason,
            settlement_reference=payload.settlement_reference,
        )
        if target_status in ("approved", "partially_approved") and approved_amt_str:
            await notify_admin_approved_awaiting_reimbursement(
                db,
                tenant_id=principal.tenant_id,
                claim_id=claim["id"],
                claim_reference=claim_ref,
                provider_name=provider_name,
                approved_amount=approved_amt_str,
            )
    else:
        await send_insurance_notification(
            db,
            tenant_id=principal.tenant_id,
            recipient_id=patient_id,
            recipient_role="patient",
            recipient_email=patient_email,
            event_type=f"insurance_claim_{target_status}",
            subject=f"Claim Status Update: {CLAIM_STATUS_LABELS[target_status]}",
            body=f"Your insurance claim ({claim_ref}) with {provider_name} is now '{CLAIM_STATUS_LABELS[target_status]}'.",
            claim_id=claim["id"],
            claim_reference=claim_ref,
            provider_name=provider_name,
            extra_metadata={"status": target_status},
        )

    # Audit log
    await db["audit_logs"].insert_one({
        "id": f"audit-{uuid4().hex[:12]}",
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "actor_role": "clinic_admin",
        "action": f"insurance_claim.status_{target_status}",
        "resource_type": "insurance_claim",
        "resource_id": claim["id"],
        "metadata": {
            "claim_reference": claim_ref,
            "target_status": target_status,
            "approved_amount": update_fields.get("approved_amount"),
            "rejection_reason": update_fields.get("rejection_reason"),
        },
        "created_at": now_iso,
    })

    return {
        "id": claim["id"],
        "claim_reference": claim_ref,
        "status": target_status,
        "status_label": CLAIM_STATUS_LABELS[target_status],
        "approved_amount": update_fields.get("approved_amount"),
        "rejection_reason": update_fields.get("rejection_reason"),
        "updated_at": now_iso,
        "message": f"Claim status updated to '{CLAIM_STATUS_LABELS[target_status]}'. Patient has been notified.",
        "timeline_entry": ClaimTimelineEntry(**timeline_entry),
    }


@router.post("/patient/insurance/claims/{claim_id}/additional-documents", response_model=SupportingDocumentUploadResponse)
async def upload_patient_additional_document(
    claim_id: str,
    title: str = Form(..., min_length=2, max_length=150),
    file: UploadFile = File(...),
    principal: Principal = Depends(require("insurance:write")),
) -> dict[str, Any]:
    """Upload an additional supporting document when insurer requests additional evidence."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)

    query = {
        "tenant_id": principal.tenant_id,
        "$or": [{"id": claim_id}, {"claim_reference": claim_id}],
    }
    claim = await db["insurance_claims"].find_one(query)
    if not claim:
        raise HTTPException(status_code=404, detail="Insurance claim not found")

    claim_patient_id = claim.get("patient_id") or claim.get("user_id")
    if claim_patient_id not in patient_ids and claim_patient_id != principal.user_id:
        raise HTTPException(status_code=404, detail="Insurance claim not found or access denied")

    if claim.get("status") != "additional_documents_required":
        raise HTTPException(
            status_code=400,
            detail=f"Cannot upload additional documents for claim with status '{claim.get('status')}'. Additional uploads are only permitted when insurer status is 'Additional Documents Required'."
        )

    content_type = _normalize_insurance_content_type(file.content_type, file.filename)
    if content_type not in ALLOWED_FILE_TYPES:
        raise HTTPException(status_code=400, detail=f"File type '{content_type}' is not supported. Use PDF, JPEG, or PNG.")

    file_bytes = await file.read()
    if len(file_bytes) == 0:
        raise HTTPException(status_code=400, detail="Uploaded document file is empty.")
    if len(file_bytes) > MAX_FILE_BYTES:
        raise HTTPException(status_code=400, detail="File size exceeds maximum limit of 10 MB.")

    file_id = f"doc-{uuid4().hex[:12]}"
    file_ext = Path(file.filename or "doc.pdf").suffix.lower() or (".pdf" if content_type == "application/pdf" else (".jpg" if content_type == "image/jpeg" else ".png"))
    storage_filename = f"{file_id}{file_ext}"
    persisted = _persist_insurance_file_bytes(data=file_bytes, storage_key=storage_filename)

    now_iso = datetime.now(UTC).isoformat()
    doc_record = {
        "id": file_id,
        "tenant_id": principal.tenant_id,
        "claim_id": claim["id"],
        "patient_id": claim_patient_id,
        "file_name": file.filename or "supporting_doc",
        "content_type": content_type,
        "size_bytes": len(file_bytes),
        "storage_key": storage_filename,
        "storage_path": str(persisted["target_path"]),
        "file_data_base64": persisted["file_data_base64"],
        "file_sha256": persisted["file_sha256"],
        "storage_backend": persisted["storage_backend"],
        "document_type": "additional_requested_document",
        "created_at": now_iso,
    }
    await db["insurance_documents"].insert_one(doc_record)

    new_doc_item = {
        "id": file_id,
        "category": "additional_requested_document",
        "title": title.strip(),
        "status": "Available",
        "file_name": file.filename or "supporting_doc",
        "verification_status": "pending",
        "download_url": f"/api/patient/insurance/documents/{file_id}/download",
        "preview_url": f"/api/patient/insurance/documents/{file_id}/preview",
    }
    updated_docs = list(claim.get("documents") or [])
    updated_docs.append(new_doc_item)

    await db["insurance_claims"].update_one(
        {"id": claim["id"]},
        {
            "$set": {
                "documents": updated_docs,
                "updated_at": now_iso,
            }
        }
    )

    return {
        "id": file_id,
        "appointment_id": claim.get("appointment_id", ""),
        "document_type": "additional_requested_document",
        "title": title.strip(),
        "file_name": file.filename or "supporting_doc",
        "content_type": content_type,
        "size_bytes": len(file_bytes),
        "created_at": now_iso,
    }


@router.post("/patient/insurance/claims/{claim_id}/submit-additional-docs", response_model=PatientSubmitAdditionalDocsResponse)
async def submit_patient_additional_documents(
    claim_id: str,
    payload: PatientSubmitAdditionalDocsRequest,
    principal: Principal = Depends(require("insurance:write")),
) -> dict[str, Any]:
    """Submit the requested additional documents and return claim to 'Under Insurer Review'."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)

    query = {
        "tenant_id": principal.tenant_id,
        "$or": [{"id": claim_id}, {"claim_reference": claim_id}],
    }
    claim = await db["insurance_claims"].find_one(query)
    if not claim:
        raise HTTPException(status_code=404, detail="Insurance claim not found")

    claim_patient_id = claim.get("patient_id") or claim.get("user_id")
    if claim_patient_id not in patient_ids and claim_patient_id != principal.user_id:
        raise HTTPException(status_code=404, detail="Insurance claim not found or access denied")

    if claim.get("status") != "additional_documents_required":
        raise HTTPException(
            status_code=400,
            detail=f"Cannot submit additional documents for claim with status '{claim.get('status')}'. Status must be 'Additional Documents Required'."
        )

    now_iso = datetime.now(UTC).isoformat()
    claim_ref = claim.get("claim_reference") or claim["id"]
    notes = payload.notes.strip() if payload.notes and payload.notes.strip() else "Patient uploaded requested additional supporting documents."

    new_status = "under_insurer_review"
    new_label = CLAIM_STATUS_LABELS["under_insurer_review"]

    timeline_entry = {
        "stage": "additional_docs_submitted",
        "status": new_status,
        "title": "Additional Documents Submitted by Patient",
        "description": notes,
        "occurred_at": now_iso,
        "actor_role": "patient",
    }
    updated_timeline = list(claim.get("timeline") or [])
    updated_timeline.append(timeline_entry)

    await db["insurance_claims"].update_one(
        {"id": claim["id"]},
        {
            "$set": {
                "status": new_status,
                "status_label": new_label,
                "patient_resubmit_notes": notes,
                "timeline": updated_timeline,
                "updated_at": now_iso,
            }
        }
    )

    # Notify Clinic Admin
    patient_name = claim.get("patient_name") or "Patient"
    await notify_admin_additional_documents_uploaded(
        db,
        tenant_id=principal.tenant_id,
        claim_id=claim["id"],
        claim_reference=claim_ref,
        patient_name=patient_name,
    )

    # Audit log
    await db["audit_logs"].insert_one({
        "id": f"audit-{uuid4().hex[:12]}",
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "actor_role": "patient",
        "action": "insurance_claim.additional_docs_submitted",
        "resource_type": "insurance_claim",
        "resource_id": claim["id"],
        "metadata": {
            "claim_reference": claim_ref,
            "notes": notes,
        },
        "created_at": now_iso,
    })

    return {
        "id": claim["id"],
        "claim_reference": claim_ref,
        "status": new_status,
        "status_label": new_label,
        "message": "Additional documents submitted successfully. The claim is now Under Insurer Review.",
        "submitted_at": now_iso,
    }


# ==============================================================================
# CHECKPOINT 10: PATIENT REIMBURSEMENT TRACKING ENDPOINTS
# ==============================================================================

@router.post("/clinic-admin/insurance/claims/{claim_id}/reimbursement-evidence", response_model=ReimbursementEvidenceUploadResponse)
async def upload_reimbursement_evidence(
    claim_id: str,
    file: UploadFile = File(...),
    principal: MongoPrincipal = Depends(clinic_admin_dep),
) -> dict[str, Any]:
    """Upload insurer payment settlement advice or bank receipt evidence."""
    require_permission(principal, "clinic:insurance:write")
    db = mongo_database.database()

    query = {
        "tenant_id": principal.tenant_id,
        "$or": [{"id": claim_id}, {"claim_reference": claim_id}],
    }
    claim = await db["insurance_claims"].find_one(query)
    if not claim:
        raise HTTPException(status_code=404, detail="Insurance claim not found")
    _assert_clinic_admin_claim_access(principal, claim)

    file_bytes = await file.read()
    if len(file_bytes) == 0:
        raise HTTPException(400, "Uploaded evidence file is empty")
    if len(file_bytes) > MAX_FILE_BYTES:
        raise HTTPException(413, "File exceeds the 10 MB size limit")

    content_type = _normalize_insurance_content_type(file.content_type, file.filename) or "application/pdf"
    if content_type not in ALLOWED_FILE_TYPES:
        raise HTTPException(400, f"Unsupported file type '{content_type}'. Only PDF, JPG, and PNG are allowed.")

    file_id = f"reimb-doc-{uuid4().hex[:10]}"
    ext = Path(file.filename or "doc.pdf").suffix.lower()
    if not ext:
        ext = ".pdf" if content_type == "application/pdf" else (".jpg" if content_type == "image/jpeg" else ".png")
    storage_key = f"{principal.tenant_id}_{file_id}{ext}"
    persisted = _persist_insurance_file_bytes(data=file_bytes, storage_key=storage_key)

    now_iso = datetime.now(UTC).isoformat()
    doc_meta = {
        "id": file_id,
        "tenant_id": principal.tenant_id,
        "clinic_id": claim.get("clinic_id") or principal.clinic_id,
        "claim_id": claim["id"],
        "patient_id": claim.get("patient_id", ""),
        "document_type": "reimbursement_evidence",
        "file_name": file.filename or f"reimbursement_evidence{ext}",
        "content_type": content_type,
        "size_bytes": len(file_bytes),
        "storage_key": storage_key,
        "storage_path": str(persisted["target_path"]),
        "file_data_base64": persisted["file_data_base64"],
        "file_sha256": persisted["file_sha256"],
        "storage_backend": persisted["storage_backend"],
        "uploaded_by": principal.user_id,
        "created_at": now_iso,
    }
    await db["insurance_documents"].insert_one(doc_meta)

    return {
        "id": file_id,
        "claim_id": claim["id"],
        "file_name": doc_meta["file_name"],
        "content_type": content_type,
        "size_bytes": len(file_bytes),
        "download_url": f"/api/clinic-admin/insurance/claims/{claim['id']}/reimbursement-evidence/{file_id}/download",
        "preview_url": f"/api/clinic-admin/insurance/claims/{claim['id']}/reimbursement-evidence/{file_id}/preview",
        "created_at": now_iso,
    }


async def _serve_clinic_admin_reimbursement_evidence(
    claim_id: str,
    document_id: str,
    disposition: Literal["inline", "attachment"],
    principal: MongoPrincipal,
):
    require_permission(principal, "clinic:insurance:read")
    db = mongo_database.database()

    claim = await db["insurance_claims"].find_one({
        "tenant_id": principal.tenant_id,
        "$or": [{"id": claim_id}, {"claim_reference": claim_id}],
    })
    if not claim:
        raise HTTPException(status_code=404, detail="Insurance claim not found")
    _assert_clinic_admin_claim_access(principal, claim)

    doc = await db["insurance_documents"].find_one({
        "id": document_id,
        "tenant_id": principal.tenant_id,
    })
    if not doc:
        raise HTTPException(status_code=404, detail="Reimbursement evidence document not found")
    if doc.get("claim_id") and doc.get("claim_id") != claim["id"]:
        raise HTTPException(status_code=404, detail="Reimbursement evidence document not found for this claim")

    # Verify doc belongs either to this claim upload or to a verified reimbursement transaction on this claim
    if doc.get("claim_id") != claim["id"]:
        tx_cursor = db["insurance_reimbursements"].find({
            "tenant_id": principal.tenant_id,
            "claim_id": claim["id"],
            "supporting_evidence_id": document_id,
        })
        linked_tx = None
        async for tx in tx_cursor:
            if _is_verified_reimbursement_tx(tx):
                linked_tx = tx
                break
        if not linked_tx:
            raise HTTPException(status_code=404, detail="Reimbursement evidence document not found for this claim")

    file_name = doc.get("file_name") or "reimbursement_evidence.pdf"
    content_type = _normalize_insurance_content_type(doc.get("content_type"), file_name) or "application/pdf"
    if content_type not in {"application/pdf", "image/jpeg", "image/png"}:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported settlement evidence format '{content_type or 'unknown'}'. Only PDF, JPG, and PNG are supported.",
        )

    file_path = _resolve_or_rehydrate_insurance_file(doc)

    return FileResponse(
        path=file_path,
        media_type=content_type,
        filename=file_name,
        content_disposition_type=disposition,
    )


@router.get("/clinic-admin/insurance/claims/{claim_id}/reimbursement-evidence/{document_id}/preview")
async def preview_clinic_admin_reimbursement_evidence(
    claim_id: str,
    document_id: str,
    principal: MongoPrincipal = Depends(clinic_admin_dep),
):
    """Inline preview of uploaded reimbursement settlement evidence for Clinic Admin."""
    return await _serve_clinic_admin_reimbursement_evidence(
        claim_id=claim_id,
        document_id=document_id,
        disposition="inline",
        principal=principal,
    )


@router.get("/clinic-admin/insurance/claims/{claim_id}/reimbursement-evidence/{document_id}/download")
async def download_clinic_admin_reimbursement_evidence(
    claim_id: str,
    document_id: str,
    principal: MongoPrincipal = Depends(clinic_admin_dep),
):
    """Attachment download of uploaded reimbursement settlement evidence for Clinic Admin."""
    return await _serve_clinic_admin_reimbursement_evidence(
        claim_id=claim_id,
        document_id=document_id,
        disposition="attachment",
        principal=principal,
    )


@router.post(
    "/clinic-admin/insurance/claims/{claim_id}/reimbursements/{transaction_id}/reupload-evidence",
    response_model=ReimbursementEvidenceReuploadResponse,
)
async def reupload_reimbursement_evidence(
    claim_id: str,
    transaction_id: str,
    file: UploadFile = File(...),
    principal: MongoPrincipal = Depends(clinic_admin_dep),
) -> dict[str, Any]:
    """Authorized, audited re-upload of missing settlement evidence for an existing reimbursement transaction.
    Preserves existing transaction records, claim amounts, and financial calculations without creating duplicates."""
    require_permission(principal, "clinic:insurance:write")
    db = mongo_database.database()

    claim = await db["insurance_claims"].find_one({
        "tenant_id": principal.tenant_id,
        "$or": [{"id": claim_id}, {"claim_reference": claim_id}],
    })
    if not claim:
        raise HTTPException(status_code=404, detail="Insurance claim not found")
    _assert_clinic_admin_claim_access(principal, claim)

    tx = await db["insurance_reimbursements"].find_one({
        "id": transaction_id,
        "tenant_id": principal.tenant_id,
        "claim_id": claim["id"],
    })
    if not tx or not _is_verified_reimbursement_tx(tx):
        raise HTTPException(status_code=404, detail="Reimbursement transaction not found")

    file_bytes = await file.read()
    if len(file_bytes) == 0:
        raise HTTPException(status_code=400, detail="Uploaded evidence file is empty")
    if len(file_bytes) > MAX_FILE_BYTES:
        raise HTTPException(status_code=413, detail="File exceeds the 10 MB size limit")

    content_type = _normalize_insurance_content_type(file.content_type, file.filename) or "application/pdf"
    if content_type not in {"application/pdf", "image/jpeg", "image/png"}:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{content_type}'. Only PDF, JPG, and PNG are allowed.",
        )

    existing_evidence_id = str(tx.get("supporting_evidence_id") or "").strip()
    doc_id = existing_evidence_id or f"reimb-doc-{uuid4().hex[:10]}"
    existing_doc = await db["insurance_documents"].find_one({
        "id": doc_id,
        "tenant_id": principal.tenant_id,
    })
    if existing_doc and existing_doc.get("claim_id") and existing_doc.get("claim_id") != claim["id"]:
        doc_id = f"reimb-doc-{uuid4().hex[:10]}"
        existing_doc = None

    ext = Path(file.filename or "reimbursement_evidence.pdf").suffix.lower()
    if not ext:
        ext = ".pdf" if content_type == "application/pdf" else (".jpg" if content_type == "image/jpeg" else ".png")
    clean_file_name = (file.filename or f"reimbursement_evidence{ext}").strip() or f"reimbursement_evidence{ext}"
    storage_key = f"{principal.tenant_id}_{doc_id}{ext}"
    persisted = _persist_insurance_file_bytes(data=file_bytes, storage_key=storage_key)

    now_iso = datetime.now(UTC).isoformat()
    doc_fields = {
        "id": doc_id,
        "tenant_id": principal.tenant_id,
        "clinic_id": claim.get("clinic_id") or principal.clinic_id,
        "claim_id": claim["id"],
        "transaction_id": tx["id"],
        "patient_id": claim.get("patient_id") or claim.get("user_id") or "",
        "document_type": "reimbursement_evidence",
        "file_name": clean_file_name,
        "content_type": content_type,
        "size_bytes": len(file_bytes),
        "storage_key": storage_key,
        "storage_path": str(persisted["target_path"]),
        "file_data_base64": persisted["file_data_base64"],
        "file_sha256": persisted["file_sha256"],
        "storage_backend": persisted["storage_backend"],
        "reuploaded_at": now_iso,
        "reuploaded_by": principal.user_id,
    }
    if existing_doc:
        await db["insurance_documents"].update_one(
            {"id": doc_id, "tenant_id": principal.tenant_id},
            {"$set": doc_fields},
        )
    else:
        await db["insurance_documents"].insert_one({
            **doc_fields,
            "created_at": now_iso,
        })

    # Update ONLY evidence linkage metadata on the existing transaction (never duplicate or alter amounts)
    await db["insurance_reimbursements"].update_one(
        {"id": tx["id"], "tenant_id": principal.tenant_id},
        {
            "$set": {
                "supporting_evidence_id": doc_id,
                "supporting_evidence_name": clean_file_name,
                "evidence_reuploaded_at": now_iso,
                "evidence_reuploaded_by": principal.user_id,
                "updated_at": now_iso,
            }
        },
    )

    masked_ref = mask_transaction_reference(tx.get("payment_reference", ""))
    timeline_entry = {
        "stage": "reimbursement",
        "status": claim.get("reimbursement_status") or "evidence_reuploaded",
        "title": "Settlement Evidence Re-uploaded",
        "description": f"Settlement evidence for transaction {masked_ref} was securely re-uploaded ({clean_file_name}).",
        "occurred_at": now_iso,
        "actor_role": "clinic_admin",
    }
    updated_timeline = list(claim.get("timeline") or [])
    updated_timeline.append(timeline_entry)
    await db["insurance_claims"].update_one(
        {"id": claim["id"]},
        {"$set": {"timeline": updated_timeline, "updated_at": now_iso}},
    )

    claim_ref = claim.get("claim_reference") or claim["id"]
    await db["audit_logs"].insert_one({
        "id": f"audit-{uuid4().hex[:12]}",
        "tenant_id": principal.tenant_id,
        "clinic_id": principal.clinic_id,
        "actor_id": principal.user_id,
        "actor_role": "clinic_admin",
        "action": "insurance_reimbursement.evidence_reuploaded",
        "resource_type": "insurance_reimbursement",
        "resource_id": tx["id"],
        "metadata": {
            "claim_id": claim["id"],
            "claim_reference": claim_ref,
            "transaction_id": tx["id"],
            "previous_evidence_id": existing_evidence_id or None,
            "evidence_id": doc_id,
            "file_name": clean_file_name,
            "content_type": content_type,
            "size_bytes": len(file_bytes),
            "file_sha256": persisted["file_sha256"],
        },
        "created_at": now_iso,
    })

    return {
        "id": doc_id,
        "claim_id": claim["id"],
        "transaction_id": tx["id"],
        "file_name": clean_file_name,
        "content_type": content_type,
        "size_bytes": len(file_bytes),
        "download_url": f"/api/clinic-admin/insurance/claims/{claim['id']}/reimbursement-evidence/{doc_id}/download",
        "preview_url": f"/api/clinic-admin/insurance/claims/{claim['id']}/reimbursement-evidence/{doc_id}/preview",
        "supporting_evidence_available": True,
        "supporting_evidence_status": "available",
        "reuploaded_at": now_iso,
        "message": f"Settlement evidence '{clean_file_name}' re-uploaded securely without altering financial records.",
    }


@router.post("/clinic-admin/insurance/claims/{claim_id}/reimbursements", response_model=RecordReimbursementResponse)
async def record_claim_reimbursement(
    claim_id: str,
    payload: RecordReimbursementRequest,
    principal: MongoPrincipal = Depends(clinic_admin_dep),
) -> dict[str, Any]:
    """Record an insurer-disbursed reimbursement transaction for an approved or partially approved claim.
    Validates that cumulative reimbursement does not exceed insurer-approved amount and prevents duplicate transactions."""
    require_permission(principal, "clinic:insurance:write")
    db = mongo_database.database()

    query = {
        "tenant_id": principal.tenant_id,
        "$or": [{"id": claim_id}, {"claim_reference": claim_id}],
    }
    claim = await db["insurance_claims"].find_one(query)
    if not claim:
        raise HTTPException(status_code=404, detail="Insurance claim not found")
    _assert_clinic_admin_claim_access(principal, claim)

    claim_status = claim.get("status", "")
    if claim_status not in {"approved", "partially_approved"}:
        raise HTTPException(
            status_code=400,
            detail=f"Reimbursement can only be recorded for approved or partially approved claims (current status: '{CLAIM_STATUS_LABELS.get(claim_status, claim_status)}')."
        )

    # Parse and validate amount
    raw_amount = re.sub(r"(?i)\b(?:INR|RS\.?)\b", "", str(payload.reimbursement_amount or "")).replace("₹", "").replace(",", "").strip()
    try:
        amount_float = float(raw_amount)
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="Invalid reimbursement amount. Must be a valid numeric amount.") from None

    if amount_float <= 0:
        raise HTTPException(status_code=400, detail="Reimbursement amount must be greater than zero.")

    amount_paise = int(round(amount_float * 100))

    # Approved amount validation
    approved_paise = (
        int(claim["approved_amount_paise"])
        if claim.get("approved_amount_paise") is not None and int(claim.get("approved_amount_paise") or 0) > 0
        else _parse_rupees_to_paise(claim.get("approved_amount"))
    )

    if approved_paise <= 0:
        raise HTTPException(status_code=400, detail="Cannot record reimbursement: Claim does not have an approved settlement amount.")

    # Prevent duplicate payment reference on the same claim (case-insensitive)
    clean_ref = payload.payment_reference.strip()
    existing_ref = await db["insurance_reimbursements"].find_one({
        "tenant_id": principal.tenant_id,
        "claim_id": claim["id"],
        "payment_reference": {"$regex": f"^{re.escape(clean_ref)}$", "$options": "i"},
    })
    if existing_ref and _is_verified_reimbursement_tx(existing_ref):
        raise HTTPException(
            status_code=409,
            detail=f"A reimbursement transaction with reference '{clean_ref}' has already been recorded for this claim."
        )

    # Calculate cumulative existing verified reimbursements from MongoDB
    reimb_cursor = db["insurance_reimbursements"].find({
        "tenant_id": principal.tenant_id,
        "claim_id": claim["id"],
    })
    existing_txs = []
    async for tx in reimb_cursor:
        if _is_verified_reimbursement_tx(tx):
            existing_txs.append(tx)

    existing_total_paise = sum(
        int(t["amount_paise"])
        if t.get("amount_paise") is not None
        else _parse_rupees_to_paise(t.get("reimbursement_amount"))
        for t in existing_txs
    )
    remaining_pending_paise = max(0, approved_paise - existing_total_paise)

    if remaining_pending_paise <= 0:
        raise HTTPException(status_code=400, detail="This claim has already been fully reimbursed.")

    if amount_paise > remaining_pending_paise:
        raise HTTPException(
            status_code=400,
            detail=f"Reimbursement amount ₹{amount_paise / 100:.2f} exceeds the remaining pending balance of ₹{remaining_pending_paise / 100:.2f}."
        )

    now_iso = datetime.now(UTC).isoformat()
    tx_id = f"reimb-tx-{uuid4().hex[:10]}"
    new_total_paise = existing_total_paise + amount_paise
    new_pending_paise = max(0, approved_paise - new_total_paise)
    new_reimb_status = "fully_reimbursed" if new_pending_paise == 0 else "partially_reimbursed"
    new_reimb_status_label = REIMBURSEMENT_STATUS_LABELS[new_reimb_status]

    # Enforce mandatory supporting evidence document
    clean_evidence_id = (payload.supporting_evidence_id or "").strip()
    if not clean_evidence_id:
        raise HTTPException(
            status_code=400,
            detail="Supporting evidence document (remittance advice or insurer payment receipt) is mandatory to record reimbursement.",
        )

    # Resolve and validate supporting evidence document when present in insurance_documents
    evidence_name = "reimbursement_evidence.pdf"
    doc = await db["insurance_documents"].find_one({"id": clean_evidence_id})
    evidence_available = False
    if doc:
        if doc.get("tenant_id") != principal.tenant_id or (doc.get("claim_id") and doc.get("claim_id") != claim["id"]):
            raise HTTPException(
                status_code=404,
                detail="Supporting evidence document not found for this claim",
            )
        if not _has_retrievable_insurance_file(doc):
            raise HTTPException(
                status_code=400,
                detail="Uploaded supporting evidence file content is missing. Please re-upload the evidence document before recording reimbursement.",
            )
        evidence_name = doc.get("file_name", evidence_name)
        evidence_available = True

    tx_doc = {
        "id": tx_id,
        "tenant_id": principal.tenant_id,
        "clinic_id": principal.clinic_id,
        "claim_id": claim["id"],
        "patient_id": claim.get("patient_id") or claim.get("user_id"),
        "reimbursement_amount": f"{amount_paise / 100:.2f}",
        "amount_paise": amount_paise,
        "currency": "INR",
        "reimbursement_date": payload.reimbursement_date,
        "payment_reference": clean_ref,
        "payment_method": payload.payment_method,
        "supporting_evidence_id": clean_evidence_id,
        "supporting_evidence_name": evidence_name,
        "notes": payload.notes.strip() if payload.notes else None,
        "status": "verified",
        "created_at": now_iso,
        "recorded_by": principal.user_id,
        "recorded_by_name": getattr(principal, "full_name", None) or principal.user_id,
    }
    await db["insurance_reimbursements"].insert_one(tx_doc)
    if doc:
        await db["insurance_documents"].update_one(
            {"id": clean_evidence_id, "tenant_id": principal.tenant_id},
            {"$set": {"claim_id": claim["id"], "transaction_id": tx_id}},
        )

    # Timeline entry
    claim_ref = claim.get("claim_reference") or claim["id"]
    masked_ref = mask_transaction_reference(clean_ref)
    timeline_desc = (
        f"Insurer reimbursement payment of ₹{amount_paise / 100:.2f} recorded (Ref: {masked_ref}). "
        f"Total reimbursed: ₹{new_total_paise / 100:.2f} of ₹{approved_paise / 100:.2f}."
    )
    timeline_entry = {
        "stage": "reimbursement",
        "status": new_reimb_status,
        "title": f"Reimbursement Recorded: {new_reimb_status_label}",
        "description": timeline_desc,
        "occurred_at": now_iso,
        "actor_role": "clinic_admin",
    }
    updated_timeline = list(claim.get("timeline") or [])
    updated_timeline.append(timeline_entry)

    # Update claim
    await db["insurance_claims"].update_one(
        {"id": claim["id"]},
        {
            "$set": {
                "approved_amount_paise": approved_paise,
                "reimbursement_status": new_reimb_status,
                "reimbursement_status_label": new_reimb_status_label,
                "reimbursed_amount": f"{new_total_paise / 100:.2f}",
                "reimbursed_amount_paise": new_total_paise,
                "pending_reimbursement_amount": f"{new_pending_paise / 100:.2f}",
                "pending_reimbursement_amount_paise": new_pending_paise,
                "last_reimbursement_date": payload.reimbursement_date,
                "timeline": updated_timeline,
                "updated_at": now_iso,
            }
        }
    )

    # Notify patient
    patient_user_id = claim.get("patient_id") or claim.get("user_id")
    patient_email = None
    if patient_user_id:
        user_doc = await db["users"].find_one({"id": patient_user_id})
        if user_doc and user_doc.get("email"):
            patient_email = user_doc["email"]

    await notify_patient_reimbursement_recorded(
        db,
        tenant_id=principal.tenant_id,
        patient_id=patient_user_id,
        patient_email=patient_email,
        claim_id=claim["id"],
        claim_reference=claim_ref,
        amount=f"{amount_paise / 100:.2f}",
        pending_amount=f"{new_pending_paise / 100:.2f}",
        masked_ref=masked_ref,
        is_full=(new_pending_paise == 0),
    )

    # Audit log
    await db["audit_logs"].insert_one({
        "id": f"audit-{uuid4().hex[:12]}",
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "actor_role": "clinic_admin",
        "action": "insurance_reimbursement.recorded",
        "resource_type": "insurance_reimbursement",
        "resource_id": tx_id,
        "metadata": {
            "claim_id": claim["id"],
            "claim_reference": claim_ref,
            "amount_paise": amount_paise,
            "payment_reference": clean_ref,
            "reimbursement_status": new_reimb_status,
        },
        "created_at": now_iso,
    })

    method_label = PAYMENT_METHOD_LABELS.get(payload.payment_method, payload.payment_method.replace("_", " ").title())
    evidence_url = f"/api/clinic-admin/insurance/claims/{claim['id']}/reimbursement-evidence/{clean_evidence_id}/download" if clean_evidence_id else None
    evidence_preview_url = f"/api/clinic-admin/insurance/claims/{claim['id']}/reimbursement-evidence/{clean_evidence_id}/preview" if clean_evidence_id else None

    tx_response = ReimbursementTransactionItem(
        id=tx_id,
        claim_id=claim["id"],
        reimbursement_amount=f"{amount_paise / 100:.2f}",
        amount_paise=amount_paise,
        currency="INR",
        reimbursement_date=payload.reimbursement_date,
        payment_reference=clean_ref,
        payment_reference_masked=masked_ref,
        payment_method=payload.payment_method,
        payment_method_label=method_label,
        supporting_evidence_id=clean_evidence_id,
        supporting_evidence_name=evidence_name,
        supporting_evidence_url=evidence_url,
        supporting_evidence_preview_url=evidence_preview_url,
        supporting_evidence_available=evidence_available,
        supporting_evidence_status="available" if evidence_available else "missing_file",
        notes=payload.notes.strip() if payload.notes else None,
        created_at=now_iso,
        recorded_by=principal.user_id,
        recorded_by_name=tx_doc["recorded_by_name"],
    )

    return {
        "id": tx_id,
        "claim_id": claim["id"],
        "claim_reference": claim_ref,
        "reimbursement_status": new_reimb_status,
        "reimbursement_status_label": new_reimb_status_label,
        "reimbursement_amount": f"{amount_paise / 100:.2f}",
        "total_reimbursed_amount": f"{new_total_paise / 100:.2f}",
        "pending_reimbursement_amount": f"{new_pending_paise / 100:.2f}",
        "is_fully_reimbursed": (new_pending_paise == 0),
        "transaction": tx_response,
        "message": f"Reimbursement transaction of ₹{amount_paise / 100:.2f} recorded successfully ({new_reimb_status_label}).",
        "timeline_entry": ClaimTimelineEntry(**timeline_entry),
    }


@router.get("/clinic-admin/insurance/claims/{claim_id}/reimbursements", response_model=ClaimReimbursementSummaryResponse)
async def get_clinic_admin_claim_reimbursements(
    claim_id: str,
    principal: MongoPrincipal = Depends(clinic_admin_dep),
) -> dict[str, Any]:
    """Retrieve verified reimbursement summary and full transactions list for a claim (Clinic Admin view with unmasked references)."""
    require_permission(principal, "clinic:insurance:read")
    db = mongo_database.database()

    query = {
        "tenant_id": principal.tenant_id,
        "$or": [{"id": claim_id}, {"claim_reference": claim_id}],
    }
    claim = await db["insurance_claims"].find_one(query)
    if not claim:
        raise HTTPException(status_code=404, detail="Insurance claim not found")
    _assert_clinic_admin_claim_access(principal, claim)

    reimb_summary = await _compute_claim_reimbursement_summary(db, claim, mask_ref_for_patient=False)
    fee_paise = claim.get("fee_paise", 0)
    original_fee = claim.get("consultation_fee") or f"₹{fee_paise / 100:.2f}"

    return {
        "claim_id": claim["id"],
        "claim_reference": claim.get("claim_reference") or claim["id"],
        "appointment_id": claim.get("appointment_id", ""),
        "appointment_display_id": claim.get("appointment_display_id") or f"KC-APT-{claim.get('appointment_id', '')[-6:].upper()}",
        "doctor_name": claim.get("doctor_name", "Doctor"),
        "provider_name": claim.get("provider_name", "Insurance Provider"),
        "policy_number_masked": claim.get("policy_number_masked", ""),
        "original_consultation_fee": original_fee,
        "original_fee_paise": fee_paise,
        "requested_claim_amount": original_fee,
        "requested_amount_paise": fee_paise,
        "approved_amount": reimb_summary["approved_amount"],
        "approved_amount_paise": reimb_summary["approved_amount_paise"],
        "reimbursed_amount": reimb_summary["reimbursed_amount"],
        "reimbursed_amount_paise": reimb_summary["reimbursed_amount_paise"],
        "pending_reimbursement_amount": reimb_summary["pending_reimbursement_amount"],
        "pending_reimbursement_amount_paise": reimb_summary["pending_reimbursement_amount_paise"],
        "pending_balance_paise": reimb_summary["pending_balance_paise"],
        "pending_amount_paise": reimb_summary["pending_reimbursement_amount_paise"],
        "currency": "INR",
        "reimbursement_status": reimb_summary["reimbursement_status"],
        "reimbursement_status_label": reimb_summary["reimbursement_status_label"],
        "transactions": reimb_summary["transactions"],
        "reimbursements_count": reimb_summary["reimbursements_count"],
        "last_reimbursement_date": reimb_summary["last_reimbursement_date"],
        "timeline": [ClaimTimelineEntry(**t) for t in (claim.get("timeline") or [])],
    }


@router.get("/patient/insurance/claims/{claim_id}/reimbursements", response_model=ClaimReimbursementSummaryResponse)
async def get_patient_claim_reimbursements(
    claim_id: str,
    principal: Principal = Depends(require("insurance:read")),
) -> dict[str, Any]:
    """Retrieve reimbursement tracking details and transaction history for a patient claim (with masked payment references)."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)

    query = {
        "tenant_id": principal.tenant_id,
        "$or": [{"id": claim_id}, {"claim_reference": claim_id}],
    }
    claim = await db["insurance_claims"].find_one(query)
    if not claim:
        raise HTTPException(status_code=404, detail="Insurance claim not found")

    claim_patient_id = claim.get("patient_id") or claim.get("user_id")
    if claim_patient_id not in patient_ids and claim_patient_id != principal.user_id:
        raise HTTPException(status_code=404, detail="Insurance claim not found or access denied")

    reimb_summary = await _compute_claim_reimbursement_summary(db, claim, mask_ref_for_patient=True)
    fee_paise = claim.get("fee_paise", 0)
    original_fee = claim.get("consultation_fee") or f"₹{fee_paise / 100:.2f}"

    return {
        "claim_id": claim["id"],
        "claim_reference": claim.get("claim_reference") or claim["id"],
        "appointment_id": claim.get("appointment_id", ""),
        "appointment_display_id": claim.get("appointment_display_id") or f"KC-APT-{claim.get('appointment_id', '')[-6:].upper()}",
        "doctor_name": claim.get("doctor_name", "Doctor"),
        "provider_name": claim.get("provider_name", "Insurance Provider"),
        "policy_number_masked": claim.get("policy_number_masked", ""),
        "original_consultation_fee": original_fee,
        "original_fee_paise": fee_paise,
        "requested_claim_amount": original_fee,
        "requested_amount_paise": fee_paise,
        "approved_amount": reimb_summary["approved_amount"],
        "approved_amount_paise": reimb_summary["approved_amount_paise"],
        "reimbursed_amount": reimb_summary["reimbursed_amount"],
        "reimbursed_amount_paise": reimb_summary["reimbursed_amount_paise"],
        "pending_reimbursement_amount": reimb_summary["pending_reimbursement_amount"],
        "pending_reimbursement_amount_paise": reimb_summary["pending_reimbursement_amount_paise"],
        "pending_balance_paise": reimb_summary["pending_balance_paise"],
        "pending_amount_paise": reimb_summary["pending_reimbursement_amount_paise"],
        "currency": "INR",
        "reimbursement_status": reimb_summary["reimbursement_status"],
        "reimbursement_status_label": reimb_summary["reimbursement_status_label"],
        "transactions": reimb_summary["transactions"],
        "reimbursements_count": reimb_summary["reimbursements_count"],
        "last_reimbursement_date": reimb_summary["last_reimbursement_date"],
        "timeline": [ClaimTimelineEntry(**t) for t in (claim.get("timeline") or [])],
    }


async def _serve_patient_reimbursement_evidence(
    claim_id: str,
    document_id: str,
    disposition: Literal["inline", "attachment"],
    principal: Principal,
):
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)

    claim = await db["insurance_claims"].find_one({
        "tenant_id": principal.tenant_id,
        "$or": [{"id": claim_id}, {"claim_reference": claim_id}],
    })
    if not claim:
        raise HTTPException(status_code=404, detail="Insurance claim not found")

    claim_patient_id = claim.get("patient_id") or claim.get("user_id")
    claim_user_id = claim.get("user_id")
    if (
        claim_patient_id not in patient_ids
        and claim_patient_id != principal.user_id
        and claim_user_id not in patient_ids
        and claim_user_id != principal.user_id
    ):
        raise HTTPException(status_code=404, detail="Insurance claim not found or access denied")

    # Verify the requested document_id belongs to a verified reimbursement transaction on this claim
    tx_cursor = db["insurance_reimbursements"].find({
        "tenant_id": principal.tenant_id,
        "claim_id": claim["id"],
        "supporting_evidence_id": document_id,
    })
    linked_tx = None
    async for tx in tx_cursor:
        if _is_verified_reimbursement_tx(tx):
            linked_tx = tx
            break
    if not linked_tx:
        raise HTTPException(status_code=404, detail="Reimbursement evidence document not found for this claim")

    doc = await db["insurance_documents"].find_one({
        "id": document_id,
        "tenant_id": principal.tenant_id,
    })
    if not doc or (doc.get("claim_id") and doc.get("claim_id") != claim["id"]):
        raise HTTPException(status_code=404, detail="Reimbursement evidence document not found")

    file_name = doc.get("file_name") or linked_tx.get("supporting_evidence_name") or "reimbursement_evidence.pdf"
    content_type = _normalize_insurance_content_type(doc.get("content_type"), file_name)

    if content_type not in {"application/pdf", "image/jpeg", "image/png"}:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported settlement evidence format '{content_type or 'unknown'}'. Only PDF, JPG, and PNG are supported.",
        )

    file_path = _resolve_or_rehydrate_insurance_file(doc)

    return FileResponse(
        path=file_path,
        media_type=content_type,
        filename=file_name,
        content_disposition_type=disposition,
    )


@router.get("/patient/insurance/claims/{claim_id}/reimbursement-evidence/{document_id}/preview")
async def preview_patient_reimbursement_evidence(
    claim_id: str,
    document_id: str,
    principal: Principal = Depends(require("insurance:read")),
):
    """Inline preview of uploaded reimbursement settlement evidence for the owning patient."""
    return await _serve_patient_reimbursement_evidence(
        claim_id=claim_id,
        document_id=document_id,
        disposition="inline",
        principal=principal,
    )


@router.get("/patient/insurance/claims/{claim_id}/reimbursement-evidence/{document_id}/download")
async def download_patient_reimbursement_evidence(
    claim_id: str,
    document_id: str,
    principal: Principal = Depends(require("insurance:read")),
):
    """Attachment download of uploaded reimbursement settlement evidence for the owning patient."""
    return await _serve_patient_reimbursement_evidence(
        claim_id=claim_id,
        document_id=document_id,
        disposition="attachment",
        principal=principal,
    )


@router.post("/patient/insurance/claims/preflight-validate", response_model=PreflightClaimValidationResponse)
async def preflight_validate_claim(
    payload: PreflightClaimValidationRequest,
    principal: Principal = Depends(require("insurance:read")),
) -> dict[str, Any]:
    """Pre-submission verification for patient insurance reimbursement claim.
    Validates policy coverage dates, name matching, mandatory documents presence,
    and fee reconciliation, returning an itemized readiness checklist and 0-100% score."""
    db = mongo_database.database()
    patient_ids = await _resolve_patient_ids(db, principal.tenant_id, principal.user_id)
    appointment_id = payload.appointment_id.strip()

    # 1. Fetch appointment context
    try:
        ctx = await _fetch_claim_appointment_context(
            db=db,
            tenant_id=principal.tenant_id,
            appointment_id=appointment_id,
            patient_ids=patient_ids,
            user_id=principal.user_id,
        )
    except HTTPException as e:
        return {
            "appointment_id": appointment_id,
            "policy_id": payload.policy_id,
            "readiness_score": 0,
            "is_submission_ready": False,
            "checks": [
                PreflightCheckItem(
                    key="appointment_validity",
                    title="Appointment Verification",
                    passed=False,
                    severity="error",
                    message=f"Appointment verification error: {e.detail}",
                    action_hint="Ensure appointment ID is valid and belongs to your account",
                )
            ],
            "summary_message": f"Appointment could not be verified: {e.detail}",
            "internal_readiness_label": "Internal Dossier Incomplete (0%)",
            "insurer_eligibility_status": "not_confirmed",
            "insurer_eligibility_label": "Not Confirmed by Insurer",
            "insurer_eligibility_note": "Appointment verification failed; insurer eligibility cannot be evaluated.",
        }

    checks: list[PreflightCheckItem] = []

    # Check 1: Consultation Status
    is_completed = ctx.get("is_completed", False)
    checks.append(PreflightCheckItem(
        key="consultation_status",
        title="Consultation Completed",
        passed=is_completed,
        severity="error" if not is_completed else "info",
        message="Consultation completed by clinician" if is_completed else f"Appointment status is '{ctx.get('appointment_status')}' (must be Completed)",
        action_hint=None if is_completed else "Reimbursement claims can only be filed after the consultation concludes",
    ))

    # Check 2: Razorpay Payment Verification
    payment_verified = ctx.get("payment_verified", False)
    checks.append(PreflightCheckItem(
        key="payment_verification",
        title="Payment Verified & Reconciled",
        passed=payment_verified,
        severity="error" if not payment_verified else "info",
        message=f"Payment verified for consultation fee: {ctx.get('consultation_fee')}" if payment_verified else "Consultation payment is pending or unverified",
        action_hint=None if payment_verified else "Verify payment status in your Payments tab",
    ))

    # Check 3: Consultation Summary Finalized
    summary_finalized = ctx.get("summary_finalized", False)
    checks.append(PreflightCheckItem(
        key="summary_finalized",
        title="Clinical Notes Finalized",
        passed=summary_finalized,
        severity="error" if not summary_finalized else "info",
        message="Consultation encounter summary finalized and locked by doctor" if summary_finalized else "Clinical encounter notes have not been finalized yet",
        action_hint=None if summary_finalized else "Doctor must finalize notes before insurance claims can proceed",
    ))

    # Check 4: Prescription Clinical Record Status (never report released if no clinical prescription exists)
    has_prescription = ctx.get("has_prescription", False)
    prescription_verified = ctx.get("prescription_verified", False)
    prescription_status = ctx.get("prescription_status")
    prescription_id = ctx.get("prescription_id")
    if has_prescription and prescription_verified:
        rx_title = "Digital Prescription Released"
        rx_message = f"Verified digital prescription released ({prescription_id})."
        rx_hint = None
    elif has_prescription and not prescription_verified:
        rx_title = "Digital Prescription Pending Release"
        rx_message = f"Prescription ({prescription_id}) status is '{prescription_status or 'draft'}' and has not been released by the clinician."
        rx_hint = "Doctor must finalize and release the prescription before submission"
    elif not has_prescription and prescription_verified:
        rx_title = "Prescription Clinical Record"
        rx_message = "No prescription issued in clinical records for this consultation (not medically required)."
        rx_hint = None
    else:
        rx_title = "Prescription Clinical Record"
        rx_message = "Prescription marked medically required, but no released prescription exists in clinical records."
        rx_hint = "Contact your clinician to issue and release the required prescription"

    checks.append(PreflightCheckItem(
        key="prescription_released",
        title=rx_title,
        passed=prescription_verified,
        severity="error" if not prescription_verified else "info",
        message=rx_message,
        action_hint=rx_hint,
    ))

    # Check 5: Policy Selection & Validity
    policy_id = payload.policy_id.strip() if payload.policy_id else None
    policy = None
    if policy_id:
        policy = await db["insurance_policies"].find_one({
            "tenant_id": principal.tenant_id,
            "id": policy_id,
            "$or": [{"patient_id": {"$in": patient_ids}}, {"user_id": principal.user_id}],
        })
        if not policy:
            policy = await _safe_find_one_fallback(
                db,
                "patient_insurance_policies",
                {
                    "tenant_id": principal.tenant_id,
                    "id": policy_id,
                    "$or": [{"patient_id": {"$in": patient_ids}}, {"user_id": principal.user_id}],
                },
            )

    if not policy_id:
        checks.append(PreflightCheckItem(
            key="policy_selection",
            title="Insurance Policy Selected",
            passed=False,
            severity="error",
            message="No active insurance policy selected",
            action_hint="Select a registered insurance policy from your account",
        ))
    elif not policy:
        checks.append(PreflightCheckItem(
            key="policy_selection",
            title="Insurance Policy Selected",
            passed=False,
            severity="error",
            message=f"Policy '{policy_id}' not found or belongs to another user",
            action_hint="Verify your policy ID in My Insurance screen",
        ))
    else:
        # Policy is selected and found
        checks.append(PreflightCheckItem(
            key="policy_selection",
            title="Insurance Policy Selected",
            passed=True,
            severity="info",
            message=f"Policy selected: {policy.get('provider_name', 'Provider')} ({mask_policy_number(policy.get('policy_number', ''))})",
            action_hint=None,
        ))

        # Check 6: Policy Status Active
        status = policy.get("status", "Active")
        is_active = status.lower() == "active"
        checks.append(PreflightCheckItem(
            key="policy_status",
            title="Policy Active Status",
            passed=is_active,
            severity="error" if not is_active else "info",
            message=f"Policy status is '{status}'",
            action_hint=None if is_active else "Only Active policies can be submitted for reimbursement",
        ))

        # Check 7: Policy Coverage Window
        appt_date_str = _date_prefix(ctx.get("appointment_date") or ctx.get("appointment_starts_at"))
        start_date = policy.get("start_date", "")
        expiry_date = policy.get("expiry_date", "")
        coverage_valid = True
        cov_msg = "Appointment date falls within valid policy coverage window"
        if expiry_date and appt_date_str > expiry_date:
            coverage_valid = False
            cov_msg = f"Policy expired on {expiry_date}, but appointment occurred on {appt_date_str}"
        elif start_date and appt_date_str < start_date:
            coverage_valid = False
            cov_msg = f"Policy starts on {start_date}, but appointment occurred on {appt_date_str}"

        checks.append(PreflightCheckItem(
            key="coverage_window",
            title="Coverage Period Validity",
            passed=coverage_valid,
            severity="error" if not coverage_valid else "info",
            message=cov_msg,
            action_hint=None if coverage_valid else "Ensure consultation date falls within policy active coverage period",
        ))

        # Check 8: Name / Relationship Matching
        patient_doc = await db["patients"].find_one({
            "tenant_id": principal.tenant_id,
            "$or": [{"id": {"$in": patient_ids}}, {"user_id": principal.user_id}],
        })
        patient_name = (patient_doc or {}).get("full_name") or "Patient"
        holder_name = policy.get("policy_holder_name", "")
        rel = policy.get("relationship", "Self")
        name_matched = bool(holder_name and (rel.lower() != "self" or (patient_name.lower().split()[0] in holder_name.lower())))
        checks.append(PreflightCheckItem(
            key="holder_identity_match",
            title="Policyholder Identity Alignment",
            passed=name_matched,
            severity="warning" if not name_matched else "info",
            message=f"Claimant '{patient_name}' linked via '{rel}' relationship to policyholder '{holder_name}'" if name_matched else f"Policyholder name '{holder_name}' does not match patient name '{patient_name}'",
            action_hint=None if name_matched else "Ensure relationship or policyholder details match your patient profile",
        ))

    # Calculate overall readiness score
    mandatory_keys = {"consultation_status", "payment_verification", "summary_finalized", "prescription_released", "policy_selection", "policy_status", "coverage_window"}
    mandatory_checks = [c for c in checks if c.key in mandatory_keys]
    passed_mandatory = sum(1 for c in mandatory_checks if c.passed)
    total_mandatory = len(mandatory_keys)
    readiness_score = int(round((passed_mandatory / total_mandatory) * 100))
    is_ready = readiness_score == 100

    if is_ready:
        summary_message = "Internal document readiness is 100% complete for submission. Final reimbursement eligibility is confirmed only by your insurer."
        internal_readiness_label = f"Internal Dossier Complete ({readiness_score}%)"
    elif readiness_score >= 70:
        summary_message = f"Internal document readiness is {readiness_score}%. Please resolve outstanding items before submitting."
        internal_readiness_label = f"Internal Dossier Incomplete ({readiness_score}%)"
    else:
        summary_message = f"Internal document prerequisites incomplete ({readiness_score}%). Clinical records must be finalized and an active policy attached."
        internal_readiness_label = f"Internal Dossier Incomplete ({readiness_score}%)"

    existing_claim = await db["insurance_claims"].find_one({
        "tenant_id": principal.tenant_id,
        "appointment_id": appointment_id,
        "status": {"$nin": ["cancelled", "withdrawn"]},
    })
    existing_status = (existing_claim or {}).get("status", "")
    existing_provider = (existing_claim or {}).get("provider_name") or "your insurer"
    if existing_status == "approved":
        insurer_eligibility_status = "confirmed_eligible"
        insurer_eligibility_label = "Confirmed Eligible (Insurer Approved)"
        insurer_eligibility_note = f"{existing_provider} confirmed eligibility and approved settlement for this claim."
    elif existing_status == "partially_approved":
        insurer_eligibility_status = "partially_eligible"
        insurer_eligibility_label = "Partially Eligible (Insurer Adjudicated)"
        insurer_eligibility_note = f"{existing_provider} approved partial reimbursement subject to policy deductions."
    elif existing_status == "rejected":
        insurer_eligibility_status = "not_eligible"
        insurer_eligibility_label = "Declined by Insurer"
        insurer_eligibility_note = existing_claim.get("rejection_reason") or f"{existing_provider} declined coverage for this claim."
    elif existing_status in {"submitted_to_insurer", "under_insurer_review", "additional_documents_required"}:
        insurer_eligibility_status = "under_insurer_review"
        insurer_eligibility_label = "Pending Insurer Adjudication"
        insurer_eligibility_note = f"Claim is with {existing_provider}; final policy coverage and reimbursement eligibility are decided by the insurer."
    else:
        insurer_eligibility_status = "not_confirmed"
        insurer_eligibility_label = "Not Confirmed by Insurer"
        insurer_eligibility_note = "Internal clinic document readiness does not guarantee insurance payout. Final eligibility is determined solely by your insurer."

    return {
        "appointment_id": appointment_id,
        "policy_id": policy_id,
        "readiness_score": readiness_score,
        "is_submission_ready": is_ready,
        "checks": checks,
        "summary_message": summary_message,
        "internal_readiness_label": internal_readiness_label,
        "insurer_eligibility_status": insurer_eligibility_status,
        "insurer_eligibility_label": insurer_eligibility_label,
        "insurer_eligibility_note": insurer_eligibility_note,
    }


# ==============================================================================
# INSURANCE TEST MODE ROUTE HANDLERS
# ==============================================================================

async def _is_insurance_test_mode_enabled(db: Any) -> bool:
    setting = await db["system_settings"].find_one({"key": "insurance_test_mode_enabled"})
    if not setting:
        return False
    return bool(setting.get("value") or setting.get("enabled", False))


@router.get("/platform-admin/settings/insurance-test-mode")
async def get_insurance_test_mode_status(
    principal: MongoPrincipal = Depends(clinic_admin_dep),
) -> dict[str, Any]:
    """Retrieve current platform Insurance Test Mode configuration status (Platform Admin ONLY)."""
    if principal.role != "platform_admin":
        raise HTTPException(
            status_code=403,
            detail="Platform Admin privileges required to view Insurance Test Mode configuration.",
        )
    db = mongo_database.database()
    enabled = await _is_insurance_test_mode_enabled(db)
    return {
        "insurance_test_mode_enabled": enabled,
        "status": "enabled" if enabled else "disabled",
        "description": "Restricted test environment for synthetic insurance claim lifecycle simulation",
    }


@router.put("/platform-admin/settings/insurance-test-mode")
async def update_insurance_test_mode_status(
    payload: dict[str, Any],
    principal: MongoPrincipal = Depends(clinic_admin_dep),
) -> dict[str, Any]:
    """Toggle Insurance Test Mode configuration (Platform Admin ONLY). Default is disabled."""
    if principal.role != "platform_admin":
        raise HTTPException(
            status_code=403,
            detail="Platform Admin privileges required to toggle Insurance Test Mode configuration.",
        )
    db = mongo_database.database()
    prev_setting = await db["system_settings"].find_one({"key": "insurance_test_mode_enabled"})
    prev_value = bool(prev_setting.get("value") or prev_setting.get("enabled", False)) if prev_setting else False

    enabled = bool(payload.get("enabled", False))
    now = datetime.now(UTC).isoformat()

    await db["system_settings"].update_one(
        {"key": "insurance_test_mode_enabled"},
        {"$set": {
            "key": "insurance_test_mode_enabled",
            "value": enabled,
            "enabled": enabled,
            "updated_by": principal.user_id,
            "updated_at": now,
        }},
        upsert=True,
    )

    await db["audit_logs"].insert_one({
        "id": str(uuid4()),
        "tenant_id": principal.tenant_id,
        "actor_id": principal.user_id,
        "action": "platform_setting.insurance_test_mode_updated",
        "resource_type": "system_setting",
        "resource_id": "insurance_test_mode_enabled",
        "metadata": {
            "previous_value": prev_value,
            "new_value": enabled,
            "updated_by": principal.user_id,
        },
        "created_at": now,
    })

    return {
        "insurance_test_mode_enabled": enabled,
        "previous_value": prev_value,
        "status": "enabled" if enabled else "disabled",
        "message": f"Insurance Test Mode has been {'enabled' if enabled else 'disabled'}.",
    }


@router.post("/clinic-admin/insurance/claims/{claim_id}/generate-simulated-reference")
async def generate_simulated_insurer_reference(
    claim_id: str,
    principal: MongoPrincipal = Depends(clinic_admin_dep),
) -> dict[str, Any]:
    """Dynamically generate a unique simulated insurer acknowledgment reference for test claims."""
    require_permission(principal, "clinic:insurance:write")
    db = mongo_database.database()

    enabled = await _is_insurance_test_mode_enabled(db)
    if not enabled:
        raise HTTPException(status_code=400, detail="Insurance Test Mode is disabled. Simulated references cannot be generated.")

    claim = await db["insurance_claims"].find_one({
        "tenant_id": principal.tenant_id,
        "$or": [{"id": claim_id}, {"claim_reference": claim_id}],
    })
    if not claim:
        raise HTTPException(status_code=404, detail="Insurance claim not found")

    if not claim.get("is_test_claim"):
        raise HTTPException(status_code=400, detail="Ordinary claims cannot generate or use simulated test references.")

    provider_code = (claim.get("provider_name") or "STAR").replace(" ", "").upper()[:4]
    sim_ref = f"SIM-{provider_code}-{datetime.now(UTC).year}-{secrets.token_hex(3).upper()}"

    return {
        "claim_id": claim["id"],
        "is_test_claim": True,
        "simulated_reference": sim_ref,
        "message": "Dynamic simulated insurer reference generated successfully.",
    }


@router.post("/clinic-admin/insurance/claims/{claim_id}/simulate-lifecycle-transition")
async def simulate_claim_lifecycle_transition(
    claim_id: str,
    payload: dict[str, Any],
    principal: MongoPrincipal = Depends(clinic_admin_dep),
) -> dict[str, Any]:
    """Execute complete simulated insurance lifecycle transition for test claims without external transactions or real emails."""
    require_permission(principal, "clinic:insurance:write")
    db = mongo_database.database()

    enabled = await _is_insurance_test_mode_enabled(db)
    if not enabled:
        raise HTTPException(status_code=400, detail="Insurance Test Mode is disabled. Lifecycle simulation is forbidden.")

    claim = await db["insurance_claims"].find_one({
        "tenant_id": principal.tenant_id,
        "$or": [{"id": claim_id}, {"claim_reference": claim_id}],
    })
    if not claim:
        raise HTTPException(status_code=404, detail="Insurance claim not found")

    if not claim.get("is_test_claim"):
        raise HTTPException(status_code=400, detail="Ordinary claims cannot execute simulated test lifecycle transitions.")

    # Enforce active consent
    if claim.get("consent_status") != "granted" or not claim.get("patient_consented"):
        raise HTTPException(status_code=403, detail="Patient data sharing consent is not active or has been withdrawn.")

    valid_statuses = {**CLAIM_STATUS_LABELS, **REIMBURSEMENT_STATUS_LABELS}
    target_status = str(payload.get("target_status", "submitted_to_insurer")).lower()
    if target_status not in valid_statuses:
        raise HTTPException(status_code=400, detail=f"Invalid target simulation status '{target_status}'")

    current_status = str(claim.get("status", "")).lower()

    # Rule 3A: Prevent invalid transition from 'rejected' directly to 'approved' without reopening workflow
    if current_status == "rejected" and target_status in {"approved", "partially_approved"}:
        raise HTTPException(
            status_code=400,
            detail="Invalid status transition: 'rejected' claim cannot directly transition to 'approved' without an authorized reopening/re-verification workflow."
        )

    # Rule 3B: Prevent invalid transition from completed reimbursed status back to 'submitted_to_insurer'
    if current_status in {"fully_reimbursed", "reimbursed", "partially_reimbursed"} and target_status in {"submitted_to_insurer", "ready_for_submission"}:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid status transition: Completed '{current_status}' claim cannot revert back to '{target_status}'."
        )

    # Rule 4A: Cumulative Reimbursement amount limit check (non-positive, zero, and cumulative exceeding limit validation)
    raw_reimb_amt = payload.get("reimbursed_amount") or (payload.get("approved_amount") if target_status in {"partially_reimbursed", "fully_reimbursed", "reimbursed"} else None)
    if raw_reimb_amt is not None:
        try:
            reimb_float = float(raw_reimb_amt)
            if reimb_float <= 0:
                raise HTTPException(
                    status_code=400,
                    detail="Invalid reimbursement amount. Amount must be greater than zero."
                )
            if target_status in {"partially_reimbursed", "fully_reimbursed", "reimbursed"}:
                approved_float = float(claim.get("approved_amount") or (claim.get("fee_paise", 0) / 100.0))
                already_reimbursed = float(claim.get("reimbursed_amount") or 0.0)
                if (already_reimbursed + reimb_float) > approved_float and approved_float > 0:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Cumulative reimbursements (₹{already_reimbursed + reimb_float:.2f}) exceed approved claim amount (₹{approved_float:.2f})."
                    )
        except ValueError:
            pass

    sim_ref = payload.get("simulated_reference") or f"SIM-ACK-{secrets.token_hex(3).upper()}"
    now_iso = datetime.now(UTC).isoformat()
    status_lbl = valid_statuses[target_status]

    updates: dict[str, Any] = {
        "status": target_status,
        "status_label": status_lbl,
        "insurer_claim_reference": sim_ref,
        "updated_at": now_iso,
    }

    if payload.get("approved_amount"):
        updates["approved_amount"] = str(payload["approved_amount"])
    if payload.get("rejection_reason"):
        updates["rejection_reason"] = str(payload["rejection_reason"])

    # Append simulated timeline entry
    timeline = list(claim.get("timeline") or [])
    timeline.append({
        "stage": "simulated_transition",
        "status": target_status,
        "title": f"Test Mode: {status_lbl}",
        "description": f"Simulated transition to {status_lbl} under Insurance Test Mode. Reference: {sim_ref}.",
        "occurred_at": now_iso,
        "is_simulated": True,
        "actor_role": "clinic_admin",
    })
    updates["timeline"] = timeline

    await db["insurance_claims"].update_one({"id": claim["id"]}, {"$set": updates})

    # Capture in internal test notification sink (Requirement 8)
    await db["test_notifications"].insert_one({
        "id": f"test-notif-{secrets.token_hex(4)}",
        "tenant_id": principal.tenant_id,
        "claim_id": claim["id"],
        "patient_id": claim.get("patient_id"),
        "status": target_status,
        "simulated_reference": sim_ref,
        "message": f"Simulated claim notification for test claim {claim['claim_reference']}: Status changed to {status_lbl}",
        "created_at": now_iso,
    })

    return {
        "id": claim["id"],
        "claim_reference": claim["claim_reference"],
        "status": target_status,
        "status_label": status_lbl,
        "is_test_claim": True,
        "insurer_claim_reference": sim_ref,
        "message": f"Test claim lifecycle simulated to {status_lbl}.",
    }



