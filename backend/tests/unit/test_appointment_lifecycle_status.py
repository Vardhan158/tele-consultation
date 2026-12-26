from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from teleconsult.kernel.authz.policy import Principal
from teleconsult.modules.consultation import doctor_routes, signaling, video_routes
from teleconsult.modules.insurance import routes as insurance_routes
from teleconsult.modules.patient_portal import routes as patient_routes

PATIENT_ID = "00000000-0000-0000-0000-000000000003"
DOCTOR_ID = "00000000-0000-0000-0000-000000000002"
TENANT_ID = "1"


def _matches(doc, query):
    for key, value in query.items():
        if key == "$or":
            if not any(_matches(doc, clause) for clause in value):
                return False
        elif isinstance(value, dict):
            if "$in" in value and doc.get(key) not in value["$in"]:
                return False
            if "$nin" in value and doc.get(key) in value["$nin"]:
                return False
            if "$lte" in value and not (
                doc.get(key) is not None and doc.get(key) <= value["$lte"]
            ):
                return False
            if "$exists" in value:
                exists = key in doc and doc.get(key) is not None
                if exists != value["$exists"]:
                    return False
        elif doc.get(key) != value:
            return False
    return True


class _Cursor:
    def __init__(self, rows):
        self.rows = list(rows)
        self._iter = None

    def sort(self, field, direction=1):
        reverse = direction == -1
        self.rows.sort(key=lambda r: str(r.get(field) or ""), reverse=reverse)
        return self

    def __aiter__(self):
        self._iter = iter(deepcopy(self.rows))
        return self

    async def __anext__(self):
        if self._iter is None:
            self._iter = iter(deepcopy(self.rows))
        try:
            return next(self._iter)
        except StopIteration as exc:
            raise StopAsyncIteration from exc

    async def to_list(self, count=None):
        return deepcopy(self.rows if count is None else self.rows[:count])


class _Collection:
    def __init__(self, rows):
        self.rows = rows
        self.update_calls = []

    def find(self, query):
        return _Cursor([row for row in self.rows if _matches(row, query)])

    async def find_one(self, query, sort=None, **kwargs):
        matches = [row for row in self.rows if _matches(row, query)]
        if not matches:
            return None
        if sort:
            field, direction = sort[0]
            matches.sort(
                key=lambda r: str(r.get(field) or ""),
                reverse=(direction == -1),
            )
        return deepcopy(matches[0])

    async def insert_one(self, document):
        self.rows.append(deepcopy(document))

    async def update_one(self, query, update, upsert=False):
        self.update_calls.append((deepcopy(query), deepcopy(update)))
        for row in self.rows:
            if _matches(row, query):
                row.update(update.get("$set", {}))
                return SimpleNamespace(matched_count=1, modified_count=1)
        if upsert:
            new_doc = {k: v for k, v in query.items() if not isinstance(v, dict)}
            new_doc.update(update.get("$set", {}))
            self.rows.append(deepcopy(new_doc))
            return SimpleNamespace(matched_count=0, modified_count=0, upserted_id=new_doc.get("id"))
        return SimpleNamespace(matched_count=0, modified_count=0)

    async def find_one_and_update(self, query, update, return_document=None, **kwargs):
        from pymongo import ReturnDocument

        for row in self.rows:
            if _matches(row, query):
                before = deepcopy(row)
                row.update(update.get("$set", {}))
                return deepcopy(row) if return_document == ReturnDocument.AFTER else before
        return None


def _build_db(rows):
    return {name: _Collection(data) for name, data in rows.items()}


def _patient_principal():
    return Principal(
        PATIENT_ID,
        TENANT_ID,
        frozenset({"patient"}),
        frozenset({"appointment:read", "consultation:join"}),
    )


def _doctor_principal():
    return Principal(
        DOCTOR_ID,
        TENANT_ID,
        frozenset({"doctor"}),
        frozenset({"consultation:complete"}),
    )


@pytest.mark.asyncio
async def test_list_appointments_never_mutates_status_from_ended_video_session(
    monkeypatch,
):
    past_start = datetime.now(UTC) - timedelta(hours=2)
    past_end = past_start + timedelta(minutes=30)
    rows = {
        "appointments": [
            {
                "id": "apt-past-confirmed",
                "tenant_id": TENANT_ID,
                "patient_id": PATIENT_ID,
                "doctor_id": DOCTOR_ID,
                "starts_at": past_start.isoformat(),
                "ends_at": past_end.isoformat(),
                "status": "confirmed",
                "payment_status": "captured",
                "base_fee_paise": 40000,
                "platform_fee_paise": 7500,
                "total_payable_paise": 47500,
                "currency": "INR",
                "type": "video",
            }
        ],
        "video_sessions": [
            {
                "id": "vid-1",
                "tenant_id": TENANT_ID,
                "appointment_id": "apt-past-confirmed",
                "status": "completed",
                "ended_at": past_end.isoformat(),
            }
        ],
        "payments": [
            {
                "id": "pay-1",
                "tenant_id": TENANT_ID,
                "appointment_id": "apt-past-confirmed",
                "status": "captured",
                "provider_transaction_id": "pay_RZP12345",
                "base_fee_paise": 40000,
                "platform_fee_paise": 7500,
                "amount_paise": 47500,
                "currency": "INR",
                "created_at": past_start.isoformat(),
            }
        ],
        "patients": [],
        "users": [{"id": PATIENT_ID, "tenant_id": TENANT_ID}],
        "doctors": [
            {
                "id": DOCTOR_ID,
                "tenant_id": TENANT_ID,
                "full_name": "Dr. Ananya Hegde",
                "specialty": "Cardiology",
                "active": True,
                "approval_status": "approved",
                "approved_for_consultation": True,
            }
        ],
        "clinic_settings": [],
    }
    db = _build_db(rows)
    monkeypatch.setattr(patient_routes.mongo_database, "database", lambda: db)
    monkeypatch.setattr(
        patient_routes,
        "get_settings",
        lambda: SimpleNamespace(mongodb_enabled=True, video_join_window_minutes=15),
    )

    result = await patient_routes.list_appointments(None, _patient_principal())

    assert len(result) == 1
    apt = result[0]
    assert apt.status == "confirmed"
    assert apt.is_session_ended is True
    assert apt.base_fee_paise == 40000
    assert apt.platform_fee_paise == 7500
    assert apt.total_payable_paise == 47500
    assert apt.payment_reference == "pay_RZP12345"
    # Ensure GET endpoint never wrote back to appointments collection
    assert rows["appointments"][0]["status"] == "confirmed"
    assert db["appointments"].update_calls == []


@pytest.mark.asyncio
async def test_video_complete_and_signaling_end_do_not_mark_appointment_completed(
    monkeypatch,
):
    rows = {
        "appointments": [
            {
                "_id": "mongo-apt-1",
                "id": "apt-call-1",
                "tenant_id": TENANT_ID,
                "patient_id": PATIENT_ID,
                "doctor_id": DOCTOR_ID,
                "status": "checked_in",
                "payment_status": "captured",
            }
        ],
        "video_sessions": [
            {
                "_id": "mongo-vid-1",
                "id": "vid-call-1",
                "tenant_id": TENANT_ID,
                "appointment_id": "apt-call-1",
                "status": "in_progress",
            }
        ],
        "video_session_events": [],
        "doctors": [
            {
                "id": DOCTOR_ID,
                "tenant_id": TENANT_ID,
                "active": True,
                "approval_status": "approved",
                "approved_for_consultation": True,
                "suspended": False,
            }
        ],
    }
    db = _build_db(rows)
    fake_mongo = SimpleNamespace(enabled=True, database=lambda: db)
    monkeypatch.setattr(video_routes, "mongo_database", fake_mongo)
    monkeypatch.setattr(signaling, "mongo_database", fake_mongo)

    async def _fake_find_video(_db, _tenant_id, session_id):
        return next(
            (v for v in rows["video_sessions"] if v["id"] == str(session_id)),
            None,
        )

    monkeypatch.setattr(video_routes, "_find_video_session", _fake_find_video)

    resp = await video_routes.complete_consultation("vid-call-1", _doctor_principal())
    assert resp.status == "completed"
    assert rows["video_sessions"][0]["status"] == "completed"
    assert rows["appointments"][0]["status"] == "checked_in"
    assert all(
        "status" not in (upd.get("$set") or {})
        for _, upd in db["appointments"].update_calls
    )

    # Re-open video session to verify signaling end_consultation also does not complete appointment
    rows["video_sessions"][0]["status"] = "in_progress"

    async def _fake_get_session(_sid):
        return {
            "role": "doctor",
            "tenant_id": TENANT_ID,
            "session_id": "vid-call-1",
            "appointment_id": "apt-call-1",
            "user_id": DOCTOR_ID,
        }

    emitted = []

    async def _fake_emit(event, payload, room=None):
        emitted.append((event, payload, room))

    monkeypatch.setattr(signaling.sio, "get_session", _fake_get_session)
    monkeypatch.setattr(signaling.sio, "emit", _fake_emit)

    await signaling.end_consultation("sid-1")
    assert rows["video_sessions"][0]["status"] == "completed"
    assert rows["appointments"][0]["status"] == "checked_in"
    assert all(
        "status" not in (upd.get("$set") or {})
        for _, upd in db["appointments"].update_calls
    )
    assert any(
        ev.get("event_type") == "consultation_ended"
        for ev in rows["video_session_events"]
    )
    assert emitted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "apt_status,apt_payment_status,pay_doc_status,expected_completed,expected_paid",
    [
        ("ended", "captured", "captured", False, True),
        ("confirmed", "captured", "captured", False, True),
        ("checked_in", "captured", "captured", False, True),
        ("cancelled", "captured", "refunded", False, False),
        ("completed", "captured", "refunded", True, False),
        ("completed", "refund_pending_approval", "captured", True, False),
        ("completed", "captured", "partially_refunded", True, False),
        ("completed", "captured", "captured", True, True),
    ],
)
async def test_insurance_claim_context_enforces_completion_and_payment_rules(
    monkeypatch,
    apt_status,
    apt_payment_status,
    pay_doc_status,
    expected_completed,
    expected_paid,
):
    rows = {
        "appointments": [
            {
                "id": "apt-ins-1",
                "tenant_id": TENANT_ID,
                "patient_id": PATIENT_ID,
                "doctor_id": DOCTOR_ID,
                "status": apt_status,
                "payment_status": apt_payment_status,
                "starts_at": (datetime.now(UTC) - timedelta(hours=3)).isoformat(),
                "currency": "INR",
            }
        ],
        "payments": [
            {
                "id": "pay-old",
                "tenant_id": TENANT_ID,
                "appointment_id": "apt-ins-1",
                "status": "captured",
                "amount_paise": 55000,
                "created_at": "2026-01-01T00:00:00+00:00",
            },
            {
                "id": "pay-new",
                "tenant_id": TENANT_ID,
                "appointment_id": "apt-ins-1",
                "status": pay_doc_status,
                "provider_transaction_id": "pay_LATEST",
                "base_fee_paise": 45000,
                "platform_fee_paise": 10000,
                "amount_paise": 55000,
                "currency": "INR",
                "created_at": "2026-01-02T00:00:00+00:00",
            },
        ],
        "doctors": [
            {
                "id": DOCTOR_ID,
                "tenant_id": TENANT_ID,
                "full_name": "Dr. Ananya Hegde",
                "specialty": "Cardiology",
            }
        ],
        "users": [],
        "consultation_summaries": [],
        "clinical_notes": [],
        "prescriptions": [],
        "insurance_claims": [],
    }
    db = _build_db(rows)

    ctx = await insurance_routes._fetch_claim_appointment_context(
        db, TENANT_ID, "apt-ins-1", [PATIENT_ID], PATIENT_ID
    )
    assert ctx["is_completed"] is expected_completed
    assert ctx["payment_verified"] is expected_paid
    assert ctx["base_fee_paise"] == 45000
    assert ctx["platform_fee_paise"] == 10000
    assert ctx["total_payable_paise"] == 55000
    assert ctx["total_paid"] == "₹550.00"
    assert ctx["consultation_fee"] == "₹450.00"
    assert ctx["razorpay_payment_id"] == "pay_LATEST"


@pytest.mark.asyncio
async def test_insurance_claim_context_has_no_hardcoded_50000_fee_fallback():
    rows = {
        "appointments": [
            {
                "id": "apt-nofee",
                "tenant_id": TENANT_ID,
                "patient_id": PATIENT_ID,
                "doctor_id": DOCTOR_ID,
                "status": "completed",
                "payment_status": "captured",
                "starts_at": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
                "currency": "INR",
            }
        ],
        "payments": [],
        "doctors": [
            {
                "id": DOCTOR_ID,
                "tenant_id": TENANT_ID,
                "full_name": "Dr. Ananya Hegde",
                "specialty": "Cardiology",
            }
        ],
        "users": [],
        "consultation_summaries": [],
        "clinical_notes": [],
        "prescriptions": [],
        "insurance_claims": [],
    }
    db = _build_db(rows)

    ctx = await insurance_routes._fetch_claim_appointment_context(
        db, TENANT_ID, "apt-nofee", [PATIENT_ID], PATIENT_ID
    )
    assert ctx["total_payable_paise"] is None
    assert ctx["fee_paise"] == 0
    assert ctx["total_paid"] == "₹0.00"
    assert ctx["consultation_fee"] == "₹0.00"


@pytest.mark.asyncio
async def test_video_end_then_finalize_note_transitions_to_completed_and_enables_claim(
    monkeypatch,
):
    past_start = datetime.now(UTC) - timedelta(hours=2)
    past_end = past_start + timedelta(minutes=30)
    other_doctor = "00000000-0000-0000-0000-000000000099"
    rows = {
        "appointments": [
            {
                "_id": "mongo-apt-fin",
                "id": "apt-fin-1",
                "tenant_id": TENANT_ID,
                "patient_id": PATIENT_ID,
                "doctor_id": DOCTOR_ID,
                "starts_at": past_start.isoformat(),
                "ends_at": past_end.isoformat(),
                "status": "checked_in",
                "checked_in_at": past_start.isoformat(),
                "payment_status": "captured",
                "base_fee_paise": 50000,
                "platform_fee_paise": 5000,
                "total_payable_paise": 55000,
                "currency": "INR",
            }
        ],
        "video_sessions": [
            {
                "_id": "mongo-vid-fin",
                "id": "vid-fin-1",
                "tenant_id": TENANT_ID,
                "appointment_id": "apt-fin-1",
                "status": "in_progress",
            }
        ],
        "clinical_notes": [
            {
                "id": "note-fin-1",
                "tenant_id": TENANT_ID,
                "appointment_id": "apt-fin-1",
                "consultation_id": "apt-fin-1",
                "status": "draft",
                "content_reference": "summary://note-fin-1",
            }
        ],
        "consultation_summaries": [],
        "prescriptions": [],
        "payments": [
            {
                "id": "pay-fin-1",
                "tenant_id": TENANT_ID,
                "appointment_id": "apt-fin-1",
                "status": "captured",
                "provider_transaction_id": "pay_FINAL1",
                "base_fee_paise": 50000,
                "platform_fee_paise": 5000,
                "amount_paise": 55000,
                "currency": "INR",
                "created_at": past_start.isoformat(),
            }
        ],
        "doctors": [
            {
                "id": DOCTOR_ID,
                "tenant_id": TENANT_ID,
                "full_name": "Dr. Ananya Hegde",
                "specialty": "Cardiology",
                "active": True,
                "approval_status": "approved",
                "approved_for_consultation": True,
                "suspended": False,
            },
            {
                "id": other_doctor,
                "tenant_id": TENANT_ID,
                "full_name": "Dr. Other Clinician",
                "specialty": "General Medicine",
                "active": True,
                "approval_status": "approved",
                "approved_for_consultation": True,
                "suspended": False,
            },
        ],
        "patients": [],
        "users": [],
        "insurance_claims": [],
    }
    db = _build_db(rows)
    fake_mongo = SimpleNamespace(enabled=True, database=lambda: db)
    monkeypatch.setattr(video_routes, "mongo_database", fake_mongo)
    monkeypatch.setattr(doctor_routes, "mongo_database", fake_mongo)
    monkeypatch.setattr(insurance_routes, "mongo_database", fake_mongo)
    monkeypatch.setattr(
        doctor_routes,
        "get_settings",
        lambda: SimpleNamespace(mongodb_enabled=True),
    )

    async def _fake_find_video(_db, _tenant_id, session_id):
        return next(
            (v for v in rows["video_sessions"] if v["id"] == str(session_id)),
            None,
        )

    monkeypatch.setattr(video_routes, "_find_video_session", _fake_find_video)

    # 1. Ending video call alone leaves appointment checked_in and ineligible for insurance
    await video_routes.complete_consultation("vid-fin-1", _doctor_principal())
    assert rows["video_sessions"][0]["status"] == "completed"
    assert rows["appointments"][0]["status"] == "checked_in"

    elig_before = await insurance_routes.check_appointment_claim_eligibility(
        "apt-fin-1", _patient_principal()
    )
    assert elig_before["is_eligible"] is False
    assert any("Completed" in msg for msg in elig_before["unmet_prerequisites"])

    # 2. Unauthorized doctor cannot finalize another clinician's encounter
    other_principal = Principal(
        other_doctor,
        TENANT_ID,
        frozenset({"doctor"}),
        frozenset({"clinical:write"}),
    )
    with pytest.raises(HTTPException) as exc_other:
        await doctor_routes.finalize_note(
            "apt-fin-1",
            "note-fin-1",
            doctor_routes.FinalizeNotePayload(prescription_required=False),
            None,
            other_principal,
        )
    assert exc_other.value.status_code == 403
    assert rows["appointments"][0]["status"] == "checked_in"

    # 3. Treating doctor finalizes encounter -> transitions to completed with summary
    doctor_write = Principal(
        DOCTOR_ID,
        TENANT_ID,
        frozenset({"doctor"}),
        frozenset({"clinical:write"}),
    )
    res = await doctor_routes.finalize_note(
        "apt-fin-1",
        "note-fin-1",
        doctor_routes.FinalizeNotePayload(prescription_required=False),
        None,
        doctor_write,
    )
    assert res["status"] == "finalized"
    assert res["appointment_status"] == "completed"
    assert rows["appointments"][0]["status"] == "completed"
    completed_at_first = rows["appointments"][0]["completed_at"]
    assert completed_at_first
    assert len(rows["consultation_summaries"]) == 1
    assert rows["consultation_summaries"][0]["status"] == "finalized"

    # 4. Repeated finalization is rejected without modifying completed_at
    with pytest.raises(HTTPException) as exc_dup:
        await doctor_routes.finalize_note(
            "apt-fin-1",
            "note-fin-1",
            doctor_routes.FinalizeNotePayload(prescription_required=False),
            None,
            doctor_write,
        )
    assert exc_dup.value.status_code == 409
    assert rows["appointments"][0]["completed_at"] == completed_at_first

    # 5. Insurance eligibility is now True with captured payment & finalized summary
    elig_after = await insurance_routes.check_appointment_claim_eligibility(
        "apt-fin-1", _patient_principal()
    )
    assert elig_after["is_eligible"] is True
    assert elig_after["total_paid"] == "₹550.00"
    assert elig_after["base_fee_paise"] == 50000
    assert elig_after["platform_fee_paise"] == 5000

    # 6. Refunding payment immediately revokes eligibility
    rows["payments"][0]["status"] = "refunded"
    elig_refunded = await insurance_routes.check_appointment_claim_eligibility(
        "apt-fin-1", _patient_principal()
    )
    assert elig_refunded["is_eligible"] is False


@pytest.mark.asyncio
async def test_finalize_note_rejects_unapproved_doctor_cancelled_and_missing_decision(
    monkeypatch,
):
    unapproved_doc = "00000000-0000-0000-0000-000000000088"
    rows = {
        "appointments": [
            {
                "id": "apt-cancel",
                "tenant_id": TENANT_ID,
                "patient_id": PATIENT_ID,
                "doctor_id": DOCTOR_ID,
                "status": "cancelled",
            },
            {
                "id": "apt-no-ev",
                "tenant_id": TENANT_ID,
                "patient_id": PATIENT_ID,
                "doctor_id": DOCTOR_ID,
                "status": "confirmed",
            },
            {
                "id": "apt-no-rx",
                "tenant_id": TENANT_ID,
                "patient_id": PATIENT_ID,
                "doctor_id": DOCTOR_ID,
                "status": "checked_in",
                "checked_in_at": datetime.now(UTC).isoformat(),
            },
        ],
        "clinical_notes": [
            {
                "id": "note-no-rx",
                "tenant_id": TENANT_ID,
                "appointment_id": "apt-no-rx",
                "consultation_id": "apt-no-rx",
                "status": "draft",
            }
        ],
        "consultation_summaries": [],
        "doctors": [
            {
                "id": DOCTOR_ID,
                "tenant_id": TENANT_ID,
                "active": True,
                "approval_status": "approved",
                "approved_for_consultation": True,
                "suspended": False,
            },
            {
                "id": unapproved_doc,
                "tenant_id": TENANT_ID,
                "active": True,
                "approval_status": "pending",
                "approved_for_consultation": False,
                "suspended": False,
            },
        ],
    }
    db = _build_db(rows)
    monkeypatch.setattr(
        doctor_routes,
        "mongo_database",
        SimpleNamespace(enabled=True, database=lambda: db),
    )
    monkeypatch.setattr(
        doctor_routes,
        "get_settings",
        lambda: SimpleNamespace(mongodb_enabled=True),
    )

    doc_principal = Principal(
        DOCTOR_ID, TENANT_ID, frozenset({"doctor"}), frozenset({"clinical:write"})
    )
    unapproved_principal = Principal(
        unapproved_doc,
        TENANT_ID,
        frozenset({"doctor"}),
        frozenset({"clinical:write"}),
    )

    with pytest.raises(HTTPException) as exc_unapp:
        await doctor_routes.finalize_note(
            "apt-no-rx",
            "note-no-rx",
            doctor_routes.FinalizeNotePayload(prescription_required=False),
            None,
            unapproved_principal,
        )
    assert exc_unapp.value.status_code == 403

    with pytest.raises(HTTPException) as exc_cancel:
        await doctor_routes.finalize_note(
            "apt-cancel",
            "note-no-rx",
            doctor_routes.FinalizeNotePayload(prescription_required=False),
            None,
            doc_principal,
        )
    assert exc_cancel.value.status_code == 409

    with pytest.raises(HTTPException) as exc_noev:
        await doctor_routes.finalize_note(
            "apt-no-ev",
            "note-no-rx",
            doctor_routes.FinalizeNotePayload(prescription_required=False),
            None,
            doc_principal,
        )
    assert exc_noev.value.status_code == 400

    with pytest.raises(HTTPException) as exc_norx:
        await doctor_routes.finalize_note(
            "apt-no-rx",
            "note-no-rx",
            doctor_routes.FinalizeNotePayload(prescription_required=None),
            None,
            doc_principal,
        )
    assert exc_norx.value.status_code == 400


@pytest.mark.asyncio
async def test_insurance_test_mode_safeguards_intact(monkeypatch):
    rows = {
        "system_settings": [],
        "insurance_claims": [
            {
                "id": "clm-real-1",
                "tenant_id": TENANT_ID,
                "is_test_claim": False,
                "provider_name": "Star Health",
                "consent_status": "granted",
                "patient_consented": True,
            }
        ],
        "audit_logs": [],
    }
    db = _build_db(rows)
    monkeypatch.setattr(
        insurance_routes,
        "mongo_database",
        SimpleNamespace(enabled=True, database=lambda: db),
    )
    monkeypatch.setattr(insurance_routes, "require_permission", lambda *_args: None)

    clinic_admin = SimpleNamespace(
        user_id="admin-1", tenant_id=TENANT_ID, role="clinic_admin"
    )

    assert await insurance_routes._is_insurance_test_mode_enabled(db) is False

    # Non-platform-admin cannot view or toggle Insurance Test Mode
    with pytest.raises(HTTPException) as exc_view:
        await insurance_routes.get_insurance_test_mode_status(clinic_admin)
    assert exc_view.value.status_code == 403

    with pytest.raises(HTTPException) as exc_upd:
        await insurance_routes.update_insurance_test_mode_status(
            {"enabled": True}, clinic_admin
        )
    assert exc_upd.value.status_code == 403

    # Disabled Test Mode rejects simulated references and transitions
    with pytest.raises(HTTPException) as exc_ref_off:
        await insurance_routes.generate_simulated_insurer_reference(
            "clm-real-1", clinic_admin
        )
    assert exc_ref_off.value.status_code == 400

    with pytest.raises(HTTPException) as exc_sim_off:
        await insurance_routes.simulate_claim_lifecycle_transition(
            "clm-real-1", {"target_status": "submitted_to_insurer"}, clinic_admin
        )
    assert exc_sim_off.value.status_code == 400

    # Even when enabled, real (non-test) claims cannot use simulated endpoints
    rows["system_settings"].append({"key": "insurance_test_mode_enabled", "value": True})
    with pytest.raises(HTTPException) as exc_ref_real:
        await insurance_routes.generate_simulated_insurer_reference(
            "clm-real-1", clinic_admin
        )
    assert exc_ref_real.value.status_code == 400

    with pytest.raises(HTTPException) as exc_sim_real:
        await insurance_routes.simulate_claim_lifecycle_transition(
            "clm-real-1", {"target_status": "submitted_to_insurer"}, clinic_admin
        )
    assert exc_sim_real.value.status_code == 400

