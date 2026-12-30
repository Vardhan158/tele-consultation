"""Authorization and anti-auto-approval regression tests for doctor, patient, clinical, and video routes."""
from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException

from teleconsult.config.settings import get_settings
from teleconsult.kernel.authz.policy import Principal
from teleconsult.kernel.mongodb.client import MongoDatabase, mongo_database
from teleconsult.modules.consultation import doctor_routes, video_routes
from teleconsult.modules.patient_portal import routes as patient_routes
from teleconsult.modules.patient_portal.schemas import AppointmentCreate
from teleconsult.modules.records import clinical_routes


class SecurityFakeCursor:
    def __init__(self, docs: list[dict]):
        self._docs = list(docs)
        self._idx = 0

    def sort(self, field: str, direction: int = 1):
        reverse = direction < 0
        self._docs.sort(key=lambda d: str(d.get(field) or ""), reverse=reverse)
        return self

    def skip(self, n: int):
        self._docs = self._docs[n:]
        return self

    def limit(self, n: int):
        self._docs = self._docs[:n]
        return self

    async def to_list(self, n: int | None = None):
        return [copy.deepcopy(d) for d in (self._docs if n is None else self._docs[:n])]

    def __aiter__(self):
        self._idx = 0
        return self

    async def __anext__(self):
        if self._idx < len(self._docs):
            doc = copy.deepcopy(self._docs[self._idx])
            self._idx += 1
            return doc
        raise StopAsyncIteration


class SecurityFakeCollection:
    def __init__(self):
        self.docs: list[dict] = []
        self.writes: list[tuple[str, dict]] = []

    def _matches(self, doc: dict, query: dict) -> bool:
        for k, v in query.items():
            if k == "$or":
                if not any(self._matches(doc, sub) for sub in v):
                    return False
            elif k == "tenant_id":
                if str(doc.get("tenant_id")) != str(v):
                    return False
            elif isinstance(v, dict):
                val = doc.get(k)
                if "$ne" in v and val == v["$ne"]:
                    return False
                if "$in" in v and val not in v["$in"]:
                    return False
                if "$nin" in v and val in v["$nin"]:
                    return False
                if "$exists" in v and ((k in doc) != bool(v["$exists"])):
                    return False
                if "$gte" in v and (val is None or not (val >= v["$gte"])):
                    return False
                if "$lte" in v and (val is None or not (val <= v["$lte"])):
                    return False
                if "$lt" in v and (val is None or not (val < v["$lt"])):
                    return False
                if "$gt" in v and (val is None or not (val > v["$gt"])):
                    return False
            else:
                if doc.get(k) != v:
                    return False
        return True

    async def insert_one(self, doc: dict):
        d = copy.deepcopy(doc)
        d.setdefault("id", str(uuid4()))
        d.setdefault("_id", d["id"])
        self.docs.append(d)
        self.writes.append(("insert_one", d))
        return type("Result", (), {"inserted_id": d["id"]})()

    async def find_one(self, query: dict, sort=None):
        matches = [copy.deepcopy(d) for d in self.docs if self._matches(d, query)]
        if not matches:
            return None
        if sort:
            field, direction = sort[0]
            matches.sort(key=lambda d: str(d.get(field) or ""), reverse=direction < 0)
        return matches[0]

    def find(self, query: dict):
        return SecurityFakeCursor([copy.deepcopy(d) for d in self.docs if self._matches(d, query)])

    async def count_documents(self, query: dict) -> int:
        return sum(1 for d in self.docs if self._matches(d, query))

    async def update_one(self, query: dict, update: dict, upsert: bool = False):
        self.writes.append(("update_one", {"query": query, "update": update, "upsert": upsert}))
        for doc in self.docs:
            if self._matches(doc, query):
                if "$set" in update:
                    doc.update(copy.deepcopy(update["$set"]))
                return type("Result", (), {"matched_count": 1, "modified_count": 1})()
        if upsert:
            new_doc = {}
            if "$setOnInsert" in update:
                new_doc.update(copy.deepcopy(update["$setOnInsert"]))
            if "$set" in update:
                new_doc.update(copy.deepcopy(update["$set"]))
            self.docs.append(new_doc)
            return type("Result", (), {"matched_count": 1, "modified_count": 1})()
        return type("Result", (), {"matched_count": 0, "modified_count": 0})()

    async def update_many(self, query: dict, update: dict):
        self.writes.append(("update_many", {"query": query, "update": update}))
        count = 0
        for doc in self.docs:
            if self._matches(doc, query):
                if "$set" in update:
                    doc.update(copy.deepcopy(update["$set"]))
                count += 1
        return type("Result", (), {"matched_count": count, "modified_count": count})()

    async def delete_one(self, query: dict):
        self.writes.append(("delete_one", {"query": query}))
        for idx, doc in enumerate(self.docs):
            if self._matches(doc, query):
                self.docs.pop(idx)
                return type("Result", (), {"deleted_count": 1})()
        return type("Result", (), {"deleted_count": 0})()

    async def find_one_and_update(self, query: dict, update: dict, return_document=True):
        self.writes.append(("find_one_and_update", {"query": query, "update": update}))
        for doc in self.docs:
            if self._matches(doc, query):
                if "$set" in update:
                    doc.update(copy.deepcopy(update["$set"]))
                return copy.deepcopy(doc)
        return None


class SecurityFakeDb:
    def __init__(self):
        self.name = "teleconsult_test"
        self.cols: dict[str, SecurityFakeCollection] = {}

    def __getitem__(self, name: str) -> SecurityFakeCollection:
        if name not in self.cols:
            self.cols[name] = SecurityFakeCollection()
        return self.cols[name]


TENANT_ID = "00000000-0000-0000-0000-000000000001"
DOC_UUID = "11111111-1111-1111-1111-111111111111"
PAT_UUID = "22222222-2222-2222-2222-222222222222"


@pytest.fixture
def sec_db(monkeypatch):
    db = SecurityFakeDb()
    monkeypatch.setattr(MongoDatabase, "enabled", property(lambda self: True))
    monkeypatch.setattr(mongo_database, "database", lambda: db)
    monkeypatch.setattr(get_settings(), "mongodb_enabled", True)
    monkeypatch.setattr(get_settings(), "default_tenant_id", TENANT_ID)
    return db


def _doctor_principal(user_id: str = DOC_UUID, tenant_id: str = TENANT_ID) -> Principal:
    return Principal(
        user_id=user_id,
        tenant_id=tenant_id,
        roles=frozenset({"doctor"}),
        permissions=frozenset({
            "doctor:appointment:read",
            "doctor:appointment:write",
            "doctor:availability:read",
            "doctor:availability:write",
            "consultation:admit",
            "consultation:complete",
            "clinical:read",
            "clinical:write",
            "clinical:publish",
        }),
    )


def _patient_principal(user_id: str = PAT_UUID, tenant_id: str = TENANT_ID) -> Principal:
    return Principal(
        user_id=user_id,
        tenant_id=tenant_id,
        roles=frozenset({"patient"}),
        permissions=frozenset({"directory:read", "appointment:create", "appointment:read"}),
    )


INELIGIBLE_DOCTOR_STATES = [
    ("missing", None),
    ("pending", {"approval_status": "pending", "active": True, "approved_for_consultation": False}),
    ("rejected", {"approval_status": "rejected", "active": False, "approved_for_consultation": False}),
    ("suspended_status", {"approval_status": "suspended", "active": True, "approved_for_consultation": True}),
    ("suspended_flag", {"approval_status": "approved", "active": True, "approved_for_consultation": True, "suspended": True}),
    ("inactive", {"approval_status": "approved", "active": False, "approved_for_consultation": True}),
    ("not_consultation_eligible", {"approval_status": "approved", "active": True, "approved_for_consultation": False}),
    ("missing_consultation_flag", {"approval_status": "approved", "active": True}),
    ("null_consultation_flag", {"approval_status": "approved", "active": True, "approved_for_consultation": None}),
]


async def _seed_common_context(db: SecurityFakeDb, doc_id: str, doctor_overrides: dict | None):
    now = datetime.now(UTC)
    future_start = (now + timedelta(hours=4)).isoformat()
    future_end = (now + timedelta(hours=4, minutes=30)).isoformat()

    await db["clinic_settings"].insert_one({
        "tenant_id": TENANT_ID,
        "timezone": "Asia/Kolkata",
        "appointment_types": ["Initial Consultation"],
        "visit_formats": ["Video Consultation"],
    })
    await db["services"].insert_one({
        "id": "svc-1",
        "tenant_id": TENANT_ID,
        "active": True,
        "assigned_doctors": [doc_id],
        "appointment_types": ["Initial Consultation"],
        "base_fee": 500,
        "platform_fee": 50,
        "currency": "INR",
    })
    if doctor_overrides is not None:
        base_doc = {
            "id": doc_id,
            "user_id": doc_id,
            "user_account_id": doc_id,
            "tenant_id": TENANT_ID,
            "full_name": "Dr. Test Clinician",
            "specialty": "Cardiology",
            "clinic_name": "Test Clinic",
            "supported_languages": ["English"],
            "urgent_care_duty": False,
        }
        base_doc.update(doctor_overrides)
        await db["doctors"].insert_one(base_doc)

    await db["appointments"].insert_one({
        "id": "apt-1",
        "tenant_id": TENANT_ID,
        "doctor_id": doc_id,
        "patient_id": PAT_UUID,
        "starts_at": future_start,
        "ends_at": future_end,
        "status": "checked_in",
        "payment_status": "captured",
        "type": "Initial Consultation",
    })
    await db["doctor_availability"].insert_one({
        "id": "slot-1",
        "tenant_id": TENANT_ID,
        "doctor_id": doc_id,
        "starts_at": (now + timedelta(hours=6)).isoformat(),
        "ends_at": (now + timedelta(hours=6, minutes=30)).isoformat(),
        "status": "available",
    })
    await db["clinical_notes"].insert_one({
        "id": "note-1",
        "tenant_id": TENANT_ID,
        "doctor_id": doc_id,
        "appointment_id": "apt-1",
        "consultation_id": "apt-1",
        "status": "draft",
        "content_reference": "Draft",
    })
    await db["urgent_care_queue"].insert_one({
        "id": "urg-1",
        "tenant_id": TENANT_ID,
        "patient_id": PAT_UUID,
        "patient_name": "Real Patient",
        "chief_complaint": "Headache",
        "status": "waiting",
        "created_at": now.isoformat(),
    })
    await db["video_sessions"].insert_one({
        "id": "vses-1",
        "tenant_id": TENANT_ID,
        "appointment_id": "apt-1",
        "patient_id": PAT_UUID,
        "status": "waiting",
    })


@pytest.mark.asyncio
@pytest.mark.parametrize("state_name,doctor_overrides", INELIGIBLE_DOCTOR_STATES)
async def test_ineligible_doctor_blocked_and_never_auto_approved(sec_db: SecurityFakeDb, state_name: str, doctor_overrides: dict | None):
    doc_id = str(UUID(int=100 + len(state_name)))
    await _seed_common_context(sec_db, doc_id, doctor_overrides)
    snapshot_before = copy.deepcopy(sec_db["doctors"].docs)
    writes_before = len(sec_db["doctors"].writes)

    principal = _doctor_principal(user_id=doc_id)
    now = datetime.now(UTC)

    calls = [
        ("join", lambda: doctor_routes.doctor_join_consultation("apt-1", principal=principal)),
        ("dashboard", lambda: doctor_routes.dashboard(principal=principal)),
        ("appointments", lambda: doctor_routes.doctor_appointments(principal=principal)),
        ("get_availability", lambda: doctor_routes.doctor_availability(principal=principal)),
        ("create_availability", lambda: doctor_routes.create_availability(
            doctor_routes.DoctorSlot(starts_at=now + timedelta(days=2), ends_at=now + timedelta(days=2, minutes=30)),
            principal=principal,
        )),
        ("delete_availability", lambda: doctor_routes.delete_availability("slot-1", principal=principal)),
        ("save_note", lambda: doctor_routes.save_note("apt-1", doctor_routes.NotePayload(content_reference="Note"), principal=principal)),
        ("appointment_notes", lambda: doctor_routes.appointment_notes("apt-1", principal=principal)),
        ("update_draft_note", lambda: doctor_routes.update_draft_note("note-1", doctor_routes.NotePayload(content_reference="Updated"), principal=principal)),
        ("patients", lambda: doctor_routes.doctor_patients(principal=principal)),
        ("patient_detail", lambda: doctor_routes.doctor_patient_detail(PAT_UUID, principal=principal)),
        ("finalize_note", lambda: doctor_routes.finalize_note("apt-1", "note-1", doctor_routes.FinalizeNotePayload(prescription_required=False), principal=principal)),
        ("note_amendments", lambda: doctor_routes.note_amendments("note-1", principal=principal)),
        ("amend_note", lambda: doctor_routes.amend_note("note-1", doctor_routes.NotePayload(content_reference="A", reason="R"), principal=principal)),
        ("toggle_urgent_care_on", lambda: doctor_routes.toggle_urgent_care(doctor_routes.UrgentCareToggle(active=True), principal=principal)),
        ("urgent_care_queue", lambda: doctor_routes.get_urgent_care_queue(principal=principal)),
        ("claim_urgent_care", lambda: doctor_routes.claim_urgent_care_ticket("urg-1", principal=principal)),
        ("get_follow_up", lambda: doctor_routes.doctor_get_follow_up("apt-1", principal=principal)),
        ("reply_follow_up", lambda: doctor_routes.doctor_reply_follow_up("apt-1", doctor_routes.FollowUpReply(message="Hi"), principal=principal)),
        ("recurring_availability", lambda: doctor_routes.create_recurring_availability(
            doctor_routes.RecurringAvailabilityPayload(days_of_week=[0, 1, 2, 3, 4], start_time="09:00", end_time="10:00"),
            principal=principal,
        )),
        ("payouts", lambda: doctor_routes.doctor_get_payouts(principal=principal)),
        ("performance_tier", lambda: doctor_routes.get_doctor_performance_tier(principal=principal)),
        ("invite_specialist", lambda: doctor_routes.invite_specialist_to_board(
            "apt-1",
            doctor_routes.InviteSpecialistRequest(
                specialist_doctor_id=DOC_UUID,
                specialty="Cardiology",
                clinical_rationale="Review ECG",
            ),
            principal=principal,
        )),
        ("board_members", lambda: doctor_routes.get_virtual_board_members("apt-1", principal=principal)),
        ("add_board_note", lambda: doctor_routes.add_virtual_board_note(
            "apt-1",
            doctor_routes.BoardNoteCreateRequest(
                clinical_observation="Stable",
                specialty_recommendation="Continue meds",
            ),
            principal=principal,
        )),
        ("board_notes", lambda: doctor_routes.get_virtual_board_notes("apt-1", principal=principal)),
        ("get_pain_map", lambda: doctor_routes.get_consultation_pain_map("apt-1", principal=principal)),
        ("annotate_pain_map", lambda: doctor_routes.annotate_consultation_pain_map(
            "apt-1",
            doctor_routes.DoctorPainAnnotationPayload(doctor_notes="Tenderness"),
            principal=principal,
        )),
        ("request_teleconsent", lambda: doctor_routes.request_in_call_teleconsent(
            "apt-1",
            doctor_routes.ClinicianTeleconsentRequestPayload(
                title="Consent",
                procedure_name="Biopsy",
                procedure_description="Outpatient",
            ),
            principal=principal,
        )),
        ("teleconsent_status", lambda: doctor_routes.get_consultation_teleconsent_status("apt-1", principal=principal)),
        ("publish_summary", lambda: clinical_routes.publish_summary(
            clinical_routes.ClinicalPublication(appointment_id="apt-1", content="Summary"),
            principal=principal,
        )),
        ("publish_prescription", lambda: clinical_routes.publish_prescription(
            clinical_routes.ClinicalPublication(appointment_id="apt-1", content="Paracetamol 500mg"),
            principal=principal,
        )),
        ("video_admit", lambda: video_routes.admit_patient("vses-1", principal=principal)),
        ("video_complete", lambda: video_routes.complete_consultation("vses-1", principal=principal)),
    ]

    for route_name, fn in calls:
        with pytest.raises(HTTPException) as exc:
            await fn()
        assert exc.value.status_code == 403, f"{route_name} returned {exc.value.status_code} for state={state_name}"

    # Verify ZERO doctor auto-creation or auto-approval mutations occurred
    assert sec_db["doctors"].docs == snapshot_before
    assert len(sec_db["doctors"].writes) == writes_before


@pytest.mark.asyncio
async def test_ineligible_doctors_hidden_from_directory_availability_and_booking(sec_db: SecurityFakeDb):
    doc_id = DOC_UUID
    await _seed_common_context(
        sec_db,
        doc_id,
        {"approval_status": "pending", "active": True, "approved_for_consultation": False},
    )
    patient = _patient_principal()

    assert await patient_routes.public_list_doctors(q=None, specialty=None, language=None, location=None) == []
    assert await patient_routes.list_doctors(
        q=None, specialty=None, language=None, location=None,
        fee_min_paise=None, fee_max_paise=None, offset=0, limit=20,
        principal=patient,
    ) == []

    with pytest.raises(HTTPException) as pub_av_exc:
        await patient_routes.public_doctor_availability(doc_id)
    assert pub_av_exc.value.status_code == 404

    with pytest.raises(HTTPException) as auth_av_exc:
        await patient_routes.doctor_availability(doc_id, principal=patient)
    assert auth_av_exc.value.status_code == 404

    future_start = datetime.now(UTC) + timedelta(hours=4)
    with pytest.raises(HTTPException) as book_exc:
        await patient_routes.book_appointment(
            AppointmentCreate(
                doctor_id=UUID(doc_id),
                starts_at=future_start,
                duration_minutes=30,
                appointment_type="Initial Consultation",
                visit_format="Video Consultation",
                patient_name="Test Patient",
            ),
            idempotency_key=None,
            principal=patient,
        )
    assert book_exc.value.status_code == 404

    # Also ensure suspended flag blocks even when approval_status="approved" and approved_for_consultation=True
    await sec_db["doctors"].update_one(
        {"id": doc_id},
        {"$set": {"approval_status": "approved", "active": True, "approved_for_consultation": True, "suspended": True}},
    )
    assert await patient_routes.public_list_doctors(q=None, specialty=None, language=None, location=None) == []
    assert await patient_routes.list_doctors(
        q=None, specialty=None, language=None, location=None,
        fee_min_paise=None, fee_max_paise=None, offset=0, limit=20,
        principal=patient,
    ) == []
    with pytest.raises(HTTPException) as susp_av_exc:
        await patient_routes.doctor_availability(doc_id, principal=patient)
    assert susp_av_exc.value.status_code == 404

    # Ensure missing and null approved_for_consultation also hide/block across directory, availability, and booking
    for bad_state in (
        {"approval_status": "approved", "active": True, "suspended": False, "approved_for_consultation": None},
    ):
        await sec_db["doctors"].update_one({"id": doc_id}, {"$set": bad_state})
        assert await patient_routes.public_list_doctors(q=None, specialty=None, language=None, location=None) == []
        assert await patient_routes.list_doctors(
            q=None, specialty=None, language=None, location=None,
            fee_min_paise=None, fee_max_paise=None, offset=0, limit=20,
            principal=patient,
        ) == []
        with pytest.raises(HTTPException) as null_pub_av:
            await patient_routes.public_doctor_availability(doc_id)
        assert null_pub_av.value.status_code == 404
        with pytest.raises(HTTPException) as null_auth_av:
            await patient_routes.doctor_availability(doc_id, principal=patient)
        assert null_auth_av.value.status_code == 404
        with pytest.raises(HTTPException) as null_book:
            await patient_routes.book_appointment(
                AppointmentCreate(
                    doctor_id=UUID(doc_id),
                    starts_at=future_start,
                    duration_minutes=30,
                    appointment_type="Initial Consultation",
                    visit_format="Video Consultation",
                    patient_name="Test Patient",
                ),
                idempotency_key=None,
                principal=patient,
            )
        assert null_book.value.status_code == 404

    # Missing key entirely (no approved_for_consultation attribute on document)
    sec_db["doctors"].docs[0].pop("approved_for_consultation", None)
    assert await patient_routes.public_list_doctors(q=None, specialty=None, language=None, location=None) == []
    assert await patient_routes.list_doctors(
        q=None, specialty=None, language=None, location=None,
        fee_min_paise=None, fee_max_paise=None, offset=0, limit=20,
        principal=patient,
    ) == []
    with pytest.raises(HTTPException) as miss_pub_av:
        await patient_routes.public_doctor_availability(doc_id)
    assert miss_pub_av.value.status_code == 404
    with pytest.raises(HTTPException) as miss_auth_av:
        await patient_routes.doctor_availability(doc_id, principal=patient)
    assert miss_auth_av.value.status_code == 404
    with pytest.raises(HTTPException) as miss_book:
        await patient_routes.book_appointment(
            AppointmentCreate(
                doctor_id=UUID(doc_id),
                starts_at=future_start,
                duration_minutes=30,
                appointment_type="Initial Consultation",
                visit_format="Video Consultation",
                patient_name="Test Patient",
            ),
            idempotency_key=None,
            principal=patient,
        )
    assert miss_book.value.status_code == 404


@pytest.mark.asyncio
async def test_approved_active_doctor_allowed_and_no_emma_mitchell_fallback(sec_db: SecurityFakeDb):
    await _seed_common_context(
        sec_db,
        DOC_UUID,
        {"approval_status": "approved", "active": True, "approved_for_consultation": True, "suspended": False},
    )
    principal = _doctor_principal(user_id=DOC_UUID)
    patient = _patient_principal()

    dash = await doctor_routes.dashboard(principal=principal)
    assert dash["approval_status"] == "approved"
    assert dash["urgent_care_eligible"] is True

    # Directory & availability expose approved active doctor
    listed = await patient_routes.list_doctors(
        q=None, specialty=None, language=None, location=None,
        fee_min_paise=None, fee_max_paise=None, offset=0, limit=20,
        principal=patient,
    )
    assert len(listed) == 1
    assert listed[0].approved_for_consultation is True

    av = await patient_routes.doctor_availability(DOC_UUID, principal=patient)
    assert len(av) == 1

    # doctor_patients & doctor_patient_detail must NOT fabricate "Emma Mitchell" or "patient@teleconsult.local"
    patients = await doctor_routes.doctor_patients(principal=principal)
    assert patients == []

    detail = await doctor_routes.doctor_patient_detail(PAT_UUID, principal=principal)
    assert detail["patient"]["full_name"] == "Patient"
    assert detail["patient"]["email"] == ""
    assert "Emma Mitchell" not in str(detail)
    assert "patient@teleconsult.local" not in str(detail)

    # Board / pain map / teleconsent / urgent care queue all succeed for approved active doctor
    assert await doctor_routes.get_virtual_board_members("apt-1", principal=principal) == []
    assert await doctor_routes.get_virtual_board_notes("apt-1", principal=principal) == []
    pain = await doctor_routes.get_consultation_pain_map("apt-1", principal=principal)
    assert pain["appointment_id"] == "apt-1"
    assert await doctor_routes.get_consultation_teleconsent_status("apt-1", principal=principal) == []
    queue = await doctor_routes.get_urgent_care_queue(principal=principal)
    assert queue["queue_count"] == 1

    # Video admit + complete succeed for approved active doctor
    admitted = await video_routes.admit_patient("vses-1", principal=principal)
    assert admitted.status == "in_progress"
    completed = await video_routes.complete_consultation("vses-1", principal=principal)
    assert completed.status == "completed"


@pytest.mark.asyncio
async def test_deactivated_doctor_can_turn_off_urgent_care_duty_without_auto_approval(sec_db: SecurityFakeDb):
    await _seed_common_context(
        sec_db,
        DOC_UUID,
        {"approval_status": "suspended", "active": False, "approved_for_consultation": False, "urgent_care_duty": True},
    )
    principal = _doctor_principal(user_id=DOC_UUID)

    res = await doctor_routes.toggle_urgent_care(doctor_routes.UrgentCareToggle(active=False), principal=principal)
    assert res["urgent_care_duty"] is False
    assert res["urgent_care_eligible"] is False

    doc = await sec_db["doctors"].find_one({"id": DOC_UUID})
    assert doc["approval_status"] == "suspended"
    assert doc["active"] is False
    assert doc["urgent_care_duty"] is False


@pytest.mark.asyncio
async def test_seed_pending_fixtures_endpoint_security_and_production_isolation(sec_db: SecurityFakeDb, monkeypatch):
    from teleconsult.modules.admin import routes as admin_routes
    from starlette.requests import Request

    # 1. Negative Test: Production, Staging, Dev, Unknown environments block test fixture seeding with 404 (Explicit Allowlist Guard)
    for restricted_env in ("production", "prod", "staging", "dev", "development", "unknown", ""):
        monkeypatch.setattr(get_settings(), "environment", restricted_env)
        monkeypatch.setattr(get_settings(), "enable_test_fixture_endpoints", True)
        req_env = Request({"type": "http", "headers": [(b"x-dev-admin-id", b"admin-super")]})
        with pytest.raises(HTTPException) as env_exc:
            await admin_routes.seed_pending_doctor_fixtures(req_env)
        assert env_exc.value.status_code == 404
        assert "strictly restricted to isolated test environments" in env_exc.value.detail

    # 2. Negative Test: Test environment with flag disabled blocks with 403
    monkeypatch.setattr(get_settings(), "environment", "test")
    monkeypatch.setattr(get_settings(), "enable_test_fixture_endpoints", False)
    req_disabled = Request({"type": "http", "headers": [(b"x-dev-admin-id", b"admin-super")]})
    with pytest.raises(HTTPException) as flag_exc:
        await admin_routes.seed_pending_doctor_fixtures(req_disabled)
    assert flag_exc.value.status_code == 403
    assert "Test fixture endpoints are disabled" in flag_exc.value.detail

    # 3. Negative Test: Database name != "teleconsult_test" blocks with 403
    monkeypatch.setattr(get_settings(), "environment", "test")
    monkeypatch.setattr(get_settings(), "enable_test_fixture_endpoints", True)
    monkeypatch.setattr(sec_db, "name", "kaizentrix_care_dev")
    mock_admin_principal = Principal(
        user_id="admin-super",
        tenant_id="00000000-0000-0000-0000-000000000001",
        roles=frozenset({"clinic_admin"}),
        permissions=frozenset({"clinic:admin"}),
    )
    async def mock_verify(req):
        return mock_admin_principal
    monkeypatch.setattr(admin_routes, "_verify_admin", mock_verify)

    req_wrong_db = Request({"type": "http", "headers": []})
    with pytest.raises(HTTPException) as db_exc:
        await admin_routes.seed_pending_doctor_fixtures(req_wrong_db)
    assert db_exc.value.status_code == 403
    assert "strictly restricted to isolated test database" in db_exc.value.detail

    # 4. Positive Test: Explicit test environment + enabled flag + teleconsult_test DB
    monkeypatch.setattr(sec_db, "name", "teleconsult_test")
    monkeypatch.setattr(get_settings(), "environment", "test")
    monkeypatch.setattr(get_settings(), "enable_test_fixture_endpoints", True)
    req_test = Request({"type": "http", "headers": []})
    res = await admin_routes.seed_pending_doctor_fixtures(req_test)
    assert res["status"] == "seeded"
    assert res["doc1_id"].startswith("doc-pending-seed-")
    assert res["doc2_id"].startswith("doc-pending-seed-")

    # Verify doctors exist in pending approval_status
    doc1 = await sec_db["doctors"].find_one({"id": res["doc1_id"]})
    doc2 = await sec_db["doctors"].find_one({"id": res["doc2_id"]})
    assert doc1["approval_status"] == "pending"
    assert doc1["approved_for_consultation"] is False
    assert doc2["approval_status"] == "pending"
    assert doc2["approved_for_consultation"] is False
