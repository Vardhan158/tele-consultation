from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient

from teleconsult.main import app
from teleconsult.modules.identity.auth_routes import password_hash
from tests.conftest import TEST_DOCTOR_ID, TEST_TENANT, grant_support_access


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_help_support_end_to_end_across_portals_on_isolated_test_db(mongodb_test_database) -> None:
    """Verify Patient, Doctor, Clinic Admin Help & Support tickets, isolation, replies, escalation & resolution."""
    db = mongodb_test_database
    now = datetime.now(UTC)

    patient_id = "20000000-0000-0000-0000-000000000201"
    doctor_user_id = TEST_DOCTOR_ID
    support_user_id = "20000000-0000-0000-0000-000000000203"
    other_tenant_user_id = "20000000-0000-0000-0000-000000000299"

    await db["doctors"].update_one(
        {"tenant_id": TEST_TENANT, "id": TEST_DOCTOR_ID},
        {
            "$set": {
                "id": TEST_DOCTOR_ID,
                "user_id": doctor_user_id,
                "user_account_id": doctor_user_id,
                "tenant_id": TEST_TENANT,
                "full_name": "Dr. Help Support",
                "email": "doctor-support@teleconsult.local",
                "active": True,
                "approval_status": "approved",
            }
        },
        upsert=True,
    )

    await db["users"].insert_many([
        {
            "id": patient_id,
            "user_id": patient_id,
            "tenant_id": TEST_TENANT,
            "full_name": "Patient Support Tester",
            "email": "patient-support@teleconsult.local",
            "mobile_number": "+919800000201",
            "password_hash": password_hash("PatientPassword123!"),
            "role": "patient",
            "verified_at": now,
            "mfa_enabled": False,
            "created_at": now,
        },
        {
            "id": doctor_user_id,
            "user_id": doctor_user_id,
            "tenant_id": TEST_TENANT,
            "full_name": "Dr. Help Support",
            "email": "doctor-support@teleconsult.local",
            "mobile_number": "+919800000202",
            "password_hash": password_hash("DoctorPassword123!"),
            "role": "doctor",
            "verified_at": now,
            "mfa_enabled": False,
            "created_at": now,
        },
        {
            "id": support_user_id,
            "user_id": support_user_id,
            "tenant_id": TEST_TENANT,
            "full_name": "Support Desk Agent",
            "email": "support-agent@teleconsult.local",
            "mobile_number": "+919800000203",
            "password_hash": password_hash("SupportPassword123!"),
            "role": "support",
            "active": True,
            "verified_at": now,
            "mfa_enabled": False,
            "created_at": now,
        },
        {
            "id": other_tenant_user_id,
            "user_id": other_tenant_user_id,
            "tenant_id": "tenant-isolated-other",
            "full_name": "Other Tenant Patient",
            "email": "other-tenant@teleconsult.local",
            "mobile_number": "+919800000299",
            "password_hash": password_hash("OtherPassword123!"),
            "role": "patient",
            "verified_at": now,
            "mfa_enabled": False,
            "created_at": now,
        },
    ])
    # Checkpoint 7: assigning unassigned portal tickets is supervisor work.
    await grant_support_access(db, TEST_TENANT, support_user_id)
    await db["patients"].insert_one({
        "id": patient_id,
        "user_id": patient_id,
        "tenant_id": TEST_TENANT,
        "full_name": "Patient Support Tester",
        "email": "patient-support@teleconsult.local",
    })

    transport = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport, base_url="https://test") as patient_client,
        AsyncClient(transport=transport, base_url="https://test") as doctor_client,
        AsyncClient(transport=transport, base_url="https://test") as admin_client,
        AsyncClient(transport=transport, base_url="https://test") as support_client,
    ):
        assert (await patient_client.post("/api/v1/auth/login", json={"email": "patient-support@teleconsult.local", "password": "PatientPassword123!"})).status_code == 200
        assert (await doctor_client.post("/api/v1/auth/login", json={"email": "doctor-support@teleconsult.local", "password": "DoctorPassword123!"})).status_code == 200
        assert (await admin_client.post("/api/v1/auth/login", json={"email": "clinic-admin@teleconsult.local", "password": "AdminPassword123!"})).status_code == 200
        assert (await support_client.post("/api/v1/auth/login", json={"email": "support-agent@teleconsult.local", "password": "SupportPassword123!"})).status_code == 200

        # 1. Patient, Doctor, and Clinic Admin each submit a ticket via their portal Help & Support API
        p_res = await patient_client.post(
            "/api/v1/support-access/tickets",
            json={
                "category": "video_connection",
                "priority": "high",
                "subject": "Patient camera permission blocked",
                "description": "Unable to enable camera inside consultation room.",
            },
        )
        assert p_res.status_code == 201, p_res.text
        p_ticket = p_res.json()

        d_res = await doctor_client.post(
            "/api/v1/support-access/tickets",
            json={
                "category": "schedule",
                "priority": "medium",
                "subject": "Doctor shift timezone display question",
                "description": "Confirming IST slot availability sync for Friday.",
            },
        )
        assert d_res.status_code == 201, d_res.text
        d_ticket = d_res.json()

        a_res = await admin_client.post(
            "/api/v1/support-access/tickets",
            json={
                "category": "billing",
                "priority": "urgent",
                "subject": "Clinic payout ledger inquiry",
                "description": "Need verification on clinic payout settlement batch.",
            },
        )
        assert a_res.status_code == 201, a_res.text
        a_ticket = a_res.json()

        # 2. Enforce strict portal ownership isolation: each user only sees their own tickets
        p_list = (await patient_client.get("/api/v1/support-access/tickets")).json()
        d_list = (await doctor_client.get("/api/v1/support-access/tickets")).json()
        a_list = (await admin_client.get("/api/v1/support-access/tickets")).json()

        assert [t["id"] for t in p_list] == [p_ticket["id"]]
        assert [t["id"] for t in d_list] == [d_ticket["id"]]
        assert [t["id"] for t in a_list] == [a_ticket["id"]]

        # Cross-user access denied (404)
        assert (await patient_client.get(f"/api/v1/support-access/tickets/{d_ticket['id']}")).status_code == 404
        assert (await doctor_client.get(f"/api/v1/support-access/tickets/{a_ticket['id']}")).status_code == 404
        assert (await admin_client.get(f"/api/v1/support-access/tickets/{p_ticket['id']}")).status_code == 404

        # Support Staff account cannot access portal self-service endpoint (403)
        assert (await support_client.get("/api/v1/support-access/tickets")).status_code == 403

        # 3. All 3 submitted tickets appear in the Support Staff Portal
        staff_tickets_res = await support_client.get("/api/v1/support-dashboard/tickets")
        assert staff_tickets_res.status_code == 200, staff_tickets_res.text
        staff_ids = {t["id"] for t in staff_tickets_res.json()["items"]}
        assert {p_ticket["id"], d_ticket["id"], a_ticket["id"]}.issubset(staff_ids)

        # 4. Support Staff assigns, adds internal note, replies publicly, escalates, and resolves Doctor's ticket
        assign_res = await support_client.patch(
            f"/api/v1/support-dashboard/tickets/{d_ticket['id']}",
            json={"assigned_to": support_user_id, "note": "Internal staff note: checking doctor timezone config"},
        )
        assert assign_res.status_code == 200, assign_res.text

        staff_reply_res = await support_client.post(
            f"/api/v1/support-dashboard/tickets/{d_ticket['id']}/replies",
            json={"message": "We checked your shift config. Can you confirm the date?", "request_user_info": True},
        )
        assert staff_reply_res.status_code == 200, staff_reply_res.text
        assert staff_reply_res.json()["status"] == "waiting_for_user"

        # Doctor sees Support Staff reply and status waiting_for_user, WITHOUT seeing internal staff note
        d_detail = (await doctor_client.get(f"/api/v1/support-access/tickets/{d_ticket['id']}")).json()
        assert d_detail["status"] == "waiting_for_user"
        assert d_detail["assigned_to_name"] == "Support Desk Agent"
        assert len(d_detail["replies"]) == 1
        assert d_detail["replies"][0]["author_role"] == "support"
        assert "notes" not in d_detail
        assert all("Internal staff note" not in h["details"] for h in d_detail["resolution_history"])

        # Doctor replies back -> status automatically moves to in_progress and appears in Support Staff Portal
        d_reply_res = await doctor_client.post(
            f"/api/v1/support-access/tickets/{d_ticket['id']}/replies",
            json={"message": "Yes, Friday Dec 5 IST morning shift."},
        )
        assert d_reply_res.status_code == 200, d_reply_res.text
        assert d_reply_res.json()["status"] == "in_progress"
        assert len(d_reply_res.json()["replies"]) == 2

        staff_detail = (await support_client.get(f"/api/v1/support-dashboard/tickets/{d_ticket['id']}")).json()
        assert len(staff_detail["replies"]) == 2
        assert staff_detail["replies"][1]["message"] == "Yes, Friday Dec 5 IST morning shift."

        # Support Staff escalates & resolves Clinic Admin's ticket
        esc_res = await support_client.patch(
            f"/api/v1/support-dashboard/tickets/{a_ticket['id']}",
            json={"escalated_to": "Billing Operations"},
        )
        assert esc_res.status_code == 200, esc_res.text
        assert esc_res.json()["escalated_to"] == "Billing Operations"

        resolve_res = await support_client.post(
            f"/api/v1/support-dashboard/tickets/{a_ticket['id']}/resolve",
            json={"resolution_summary": "Verified settlement batch #882 and synced payout ledger."},
        )
        assert resolve_res.status_code == 200, resolve_res.text

        # Clinic Admin inspects Ticket Details & Resolution History
        a_detail = (await admin_client.get(f"/api/v1/support-access/tickets/{a_ticket['id']}")).json()
        assert a_detail["status"] == "resolved"
        assert a_detail["priority"] == "urgent"
        assert a_detail["resolution_summary"] == "Verified settlement batch #882 and synced payout ledger."
        assert a_detail["resolved_by_name"] == "Support Desk Agent"
        assert any(h["action"] == "escalated" for h in a_detail["resolution_history"])
        assert any(h["action"] == "ticket_resolution_verified" for h in a_detail["resolution_history"])

        # Clinic Admin reopens resolved ticket -> visible in Support Staff Portal
        reopen_res = await admin_client.post(
            f"/api/v1/support-access/tickets/{a_ticket['id']}/reopen",
            json={"reason": "Need PDF remittance advice attached as well."},
        )
        assert reopen_res.status_code == 200, reopen_res.text
        assert reopen_res.json()["status"] == "reopened"

        staff_after_reopen = (await support_client.get(f"/api/v1/support-dashboard/tickets/{a_ticket['id']}")).json()
        assert staff_after_reopen["status"] == "reopened"
