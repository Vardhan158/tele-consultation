"""Checkpoint 2 Integration Tests on isolated teleconsult_test database:
Escalation Collection Synchronization, Bidirectional Sync, Tenant/Clinic Isolation, and Idempotent Migration.
"""
import secrets
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from teleconsult.config.settings import get_settings
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.kernel.mongodb.migrations import migrate_legacy_escalations_to_support_escalations
from teleconsult.main import app
from teleconsult.modules.identity.auth_routes import password_hash, token_hash
from tests.conftest import grant_support_access


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_escalation_lifecycle_bidirectional_sync_isolation_and_migration(mongodb_test_database) -> None:
    settings = get_settings()
    assert "teleconsult_test" in settings.mongodb_database
    assert "kaizentrix_care_dev" not in settings.mongodb_uri

    db = mongodb_test_database
    assert db.name == "teleconsult_test"

    now = datetime.now(UTC)
    tenant_a = settings.default_tenant_id
    tenant_b = f"tenant-b-{secrets.token_hex(4)}"

    patient_a_id = f"pat-esc-a-{secrets.token_hex(4)}"
    support_a_id = f"sup-esc-a-{secrets.token_hex(4)}"
    secops_a_id = f"sec-esc-a-{secrets.token_hex(4)}"
    support_b_id = f"sup-esc-b-{secrets.token_hex(4)}"
    secops_b_id = f"sec-esc-b-{secrets.token_hex(4)}"
    support_clinic_b_id = f"sup-clinic-b-{secrets.token_hex(4)}"

    created_ticket_ids: list[str] = []
    created_escalation_ids: list[str] = []
    created_incident_ids: list[str] = []
    legacy_esc_id = f"ESC-LEG-{secrets.token_hex(4)}"
    legacy_ticket_id = f"SUP-LEG-{secrets.token_hex(4)}"

    await db["users"].insert_many([
        {
            "id": patient_a_id,
            "user_id": patient_a_id,
            "tenant_id": tenant_a,
            "full_name": "Escalation Patient A",
            "email": f"{patient_a_id.lower()}@teleconsult.local",
            "password_hash": password_hash("PatientPass#123"),
            "role": "patient",
            "active": True,
            "verified_at": now.isoformat(),
        },
        {
            "id": support_a_id,
            "user_id": support_a_id,
            "tenant_id": tenant_a,
            "full_name": "Support Agent A",
            "email": f"{support_a_id.lower()}@teleconsult.local",
            "password_hash": password_hash("SupportPass#123"),
            "role": "support",
            "active": True,
            "must_change_password": False,
            "verified_at": now.isoformat(),
        },
        {
            "id": secops_a_id,
            "user_id": secops_a_id,
            "tenant_id": tenant_a,
            "full_name": "SecOps Responder A",
            "email": f"{secops_a_id.lower()}@teleconsult.local",
            "password_hash": password_hash("SecopsPass#123"),
            "role": "secops",
            "active": True,
            "must_change_password": False,
            "verified_at": now.isoformat(),
        },
        {
            "id": support_clinic_b_id,
            "user_id": support_clinic_b_id,
            "tenant_id": tenant_a,
            "clinic_id": "clinic-b-isolated",
            "full_name": "Support Agent Clinic B",
            "email": f"{support_clinic_b_id.lower()}@teleconsult.local",
            "password_hash": password_hash("SupportClinicB#123"),
            "role": "support",
            "active": True,
            "must_change_password": False,
            "verified_at": now.isoformat(),
        },
        {
            "id": support_b_id,
            "user_id": support_b_id,
            "tenant_id": tenant_b,
            "full_name": "Support Agent B",
            "email": f"{support_b_id.lower()}@teleconsult.local",
            "password_hash": password_hash("SupportPassB#123"),
            "role": "support",
            "active": True,
            "must_change_password": False,
            "verified_at": now.isoformat(),
        },
        {
            "id": secops_b_id,
            "user_id": secops_b_id,
            "tenant_id": tenant_b,
            "full_name": "SecOps Responder B",
            "email": f"{secops_b_id.lower()}@teleconsult.local",
            "password_hash": password_hash("SecopsPassB#123"),
            "role": "secops",
            "active": True,
            "must_change_password": False,
            "verified_at": now.isoformat(),
        },
    ])

    # Checkpoint 7: triage of unassigned tickets and escalation management is supervisor work.
    for grant_tenant, grant_user in ((tenant_a, support_a_id), (tenant_a, support_clinic_b_id), (tenant_b, support_b_id)):
        await grant_support_access(db, grant_tenant, grant_user, role="support_supervisor")

    # Create direct authenticated sessions for Tenant B & Clinic B accounts (Tenant B uses isolated tenant_id)
    raw_sup_b = f"sess-{secrets.token_hex(12)}"
    raw_sec_b = f"sess-{secrets.token_hex(12)}"
    raw_sup_clinic_b = f"sess-{secrets.token_hex(12)}"
    await db["user_sessions"].insert_many([
        {"id": f"us-{secrets.token_hex(4)}", "tenant_id": tenant_b, "user_id": support_b_id, "token_hash": token_hash(raw_sup_b), "expires_at": now + timedelta(hours=4)},
        {"id": f"us-{secrets.token_hex(4)}", "tenant_id": tenant_b, "user_id": secops_b_id, "token_hash": token_hash(raw_sec_b), "expires_at": now + timedelta(hours=4)},
        {"id": f"us-{secrets.token_hex(4)}", "tenant_id": tenant_a, "user_id": support_clinic_b_id, "token_hash": token_hash(raw_sup_clinic_b), "expires_at": now + timedelta(hours=4)},
    ])

    transport = ASGITransport(app=app)
    try:
        async with (
            AsyncClient(transport=transport, base_url="https://test") as patient_a_client,
            AsyncClient(transport=transport, base_url="https://test") as support_a_client,
            AsyncClient(transport=transport, base_url="https://test") as secops_a_client,
            AsyncClient(transport=transport, base_url="https://test", cookies={"teleconsult_session": raw_sup_b}) as support_b_client,
            AsyncClient(transport=transport, base_url="https://test", cookies={"teleconsult_session": raw_sec_b}) as secops_b_client,
            AsyncClient(transport=transport, base_url="https://test", cookies={"teleconsult_session": raw_sup_clinic_b}) as clinic_b_client,
        ):
            assert (await patient_a_client.post("/api/v1/auth/login", json={"email": f"{patient_a_id.lower()}@teleconsult.local", "password": "PatientPass#123"})).status_code == 200
            assert (await support_a_client.post("/api/v1/auth/login", json={"email": f"{support_a_id.lower()}@teleconsult.local", "password": "SupportPass#123"})).status_code == 200
            assert (await secops_a_client.post("/api/v1/auth/login", json={"email": f"{secops_a_id.lower()}@teleconsult.local", "password": "SecopsPass#123"})).status_code == 200

            # 1. Patient submits Ticket #1 in Tenant A
            t1_res = await patient_a_client.post(
                "/api/v1/support-access/tickets",
                json={
                    "category": "technical",
                    "priority": "urgent",
                    "subject": "Suspicious session drop during video call",
                    "description": "Video consultation terminated with unauthorized session warning.",
                },
            )
            assert t1_res.status_code == 201, t1_res.text
            t1_id = t1_res.json()["id"]
            created_ticket_ids.append(t1_id)

            # 2. Support escalates Ticket #1 to Security & Operations -> stored ONLY in support_escalations
            esc_res = await support_a_client.post(
                "/api/v1/support-dashboard/escalations",
                json={
                    "original_ticket_id": t1_id,
                    "escalation_category": "account_security",
                    "destination_team": "Security & Operations",
                    "priority": "urgent",
                    "reason": "Potential auth token hijack alert",
                    "impact_description": "Patient kicked from active consultation",
                },
            )
            assert esc_res.status_code == 200, esc_res.text
            esc1 = esc_res.json()
            esc1_id = esc1["id"]
            created_escalation_ids.append(esc1_id)
            assert esc1["status"] == "PENDING"

            # Authoritative collection check + no legacy write + duplicate prevention
            persisted_esc = await db["support_escalations"].find_one({"tenant_id": tenant_a, "id": esc1_id})
            assert persisted_esc is not None
            assert await db["escalations"].find_one({"tenant_id": tenant_a, "id": esc1_id}) is None

            dup_res = await support_a_client.post(
                "/api/v1/support-dashboard/escalations",
                json={
                    "original_ticket_id": t1_id,
                    "escalation_category": "account_security",
                    "destination_team": "Security & Operations",
                    "priority": "urgent",
                    "reason": "Duplicate escalation attempt",
                    "impact_description": "Should return existing without creating duplicate",
                },
            )
            assert dup_res.status_code == 200
            assert dup_res.json()["id"] == esc1_id
            assert await db["support_escalations"].count_documents({"tenant_id": tenant_a, "original_ticket_id": t1_id}) == 1

            # 3. SecOps lists escalations and creates an Incident linked to Ticket #1
            sec_esc_list = await secops_a_client.get("/api/v1/secops-dashboard/escalations")
            assert sec_esc_list.status_code == 200, sec_esc_list.text
            assert any(item["id"] == esc1_id for item in sec_esc_list.json()["items"])

            inc_res = await secops_a_client.post(
                "/api/v1/secops-dashboard/incidents",
                json={
                    "title": "Auth Token Replay Anomaly",
                    "category": "SECURITY",
                    "severity": "SEV-1",
                    "description": "Investigating session termination anomaly linked to patient ticket.",
                    "linked_support_ticket_id": t1_id,
                },
            )
            assert inc_res.status_code == 200, inc_res.text
            inc1_id = inc_res.json()["id"]
            created_incident_ids.append(inc1_id)

            # Verify escalation linked to incident_id automatically
            esc_after_link = await db["support_escalations"].find_one({"tenant_id": tenant_a, "id": esc1_id})
            assert esc_after_link["incident_id"] == inc1_id

            # 4. SecOps assigns & updates incident to INVESTIGATING -> syncs escalation to ACCEPTED/IN_PROGRESS
            inc_assign = await secops_a_client.patch(
                f"/api/v1/secops-dashboard/incidents/{inc1_id}",
                json={"assigned_owner": secops_a_id, "status": "INVESTIGATING"},
            )
            assert inc_assign.status_code == 200, inc_assign.text
            esc_after_investigate = await db["support_escalations"].find_one({"tenant_id": tenant_a, "id": esc1_id})
            assert esc_after_investigate["assigned_owner"] == secops_a_id
            assert esc_after_investigate["status"] == "IN_PROGRESS"

            # 5. SecOps resolves Incident -> syncs support_escalations + support_tickets + portal view
            inc_resolve = await secops_a_client.patch(
                f"/api/v1/secops-dashboard/incidents/{inc1_id}",
                json={
                    "status": "RESOLVED",
                    "resolution_summary": "Revoked stale cookie session and rotated signing cache.",
                },
            )
            assert inc_resolve.status_code == 200, inc_resolve.text

            esc_after_resolve = await db["support_escalations"].find_one({"tenant_id": tenant_a, "id": esc1_id})
            assert esc_after_resolve["status"] == "RESOLVED"
            assert esc_after_resolve["resolution_summary"] == "Revoked stale cookie session and rotated signing cache."
            assert esc_after_resolve.get("resolved_at") is not None

            ticket_after_resolve = await db["support_tickets"].find_one({"tenant_id": tenant_a, "id": t1_id})
            assert ticket_after_resolve["status"] == "in_progress"
            assert ticket_after_resolve["escalation_resolved"] is True
            assert "Rotated" in ticket_after_resolve["escalation_resolution_summary"] or "Revoked stale cookie session" in ticket_after_resolve["escalation_resolution_summary"]

            portal_detail = await patient_a_client.get(f"/api/v1/support-access/tickets/{t1_id}")
            assert portal_detail.status_code == 200, portal_detail.text
            assert portal_detail.json()["escalation_resolved"] is True
            assert portal_detail.json()["escalation_resolution_summary"] == "Revoked stale cookie session and rotated signing cache."

            # 6. Test direct SecOps escalation assignment & resolution on Ticket #2
            t2_res = await support_a_client.post(
                "/api/v1/support-dashboard/tickets",
                json={
                    "requester_name": "Clinic A Doctor",
                    "requester_role": "DOCTOR",
                    "category": "technical",
                    "priority": "high",
                    "subject": "Clinic A TURN relay timeout",
                    "description": "WebRTC ICE relay timed out on Clinic A workspace.",
                },
            )
            assert t2_res.status_code == 200, t2_res.text
            t2_id = t2_res.json()["id"]
            created_ticket_ids.append(t2_id)
            # Tag Ticket #2 with an explicit clinic_id for clinic-level isolation verification
            await db["support_tickets"].update_one({"tenant_id": tenant_a, "id": t2_id}, {"$set": {"clinic_id": "clinic-a-isolated"}})

            esc2_res = await support_a_client.post(
                "/api/v1/support-dashboard/escalations",
                json={
                    "original_ticket_id": t2_id,
                    "escalation_category": "video_infrastructure",
                    "destination_team": "Technical Operations",
                    "priority": "high",
                    "reason": "TURN timeout investigation",
                    "impact_description": "Call audio drops after 90s",
                },
            )
            assert esc2_res.status_code == 200, esc2_res.text
            esc2_id = esc2_res.json()["id"]
            created_escalation_ids.append(esc2_id)

            sec_claim = await secops_a_client.patch(
                f"/api/v1/secops-dashboard/escalations/{esc2_id}",
                json={"assigned_owner": secops_a_id},
            )
            assert sec_claim.status_code == 200, sec_claim.text
            assert sec_claim.json()["status"] == "ACCEPTED"

            sec_esc_resolve = await secops_a_client.patch(
                f"/api/v1/secops-dashboard/escalations/{esc2_id}",
                json={"status": "RESOLVED", "resolution_summary": "Switched primary TURN node to Mumbai edge."},
            )
            assert sec_esc_resolve.status_code == 200, sec_esc_resolve.text
            assert sec_esc_resolve.json()["status"] == "RESOLVED"

            t2_after = await support_a_client.get(f"/api/v1/support-dashboard/tickets/{t2_id}")
            assert t2_after.status_code == 200
            assert t2_after.json()["escalation_resolved"] is True
            assert t2_after.json()["escalation_resolution_summary"] == "Switched primary TURN node to Mumbai edge."

            # 7. Cross-Tenant & Cross-Clinic Access Rejection Tests
            # 7a. Tenant B SecOps creates an incident in Tenant B, then tries to link Tenant A ticket -> 404!
            inc_b_res = await secops_b_client.post(
                "/api/v1/secops-dashboard/incidents",
                json={
                    "title": "Tenant B Unrelated Incident",
                    "category": "AVAILABILITY",
                    "severity": "SEV-3",
                    "description": "Isolated tenant B incident",
                },
            )
            assert inc_b_res.status_code == 200, inc_b_res.text
            inc_b_id = inc_b_res.json()["id"]
            created_incident_ids.append(inc_b_id)

            cross_link_patch = await secops_b_client.patch(
                f"/api/v1/secops-dashboard/incidents/{inc_b_id}",
                json={"link_support_ticket_id": t1_id},
            )
            assert cross_link_patch.status_code == 404

            cross_link_create = await secops_b_client.post(
                "/api/v1/secops-dashboard/incidents",
                json={
                    "title": "Cross-tenant ticket probe",
                    "category": "SECURITY",
                    "severity": "SEV-2",
                    "description": "Attempting to link Tenant A ticket from Tenant B",
                    "linked_support_ticket_id": t1_id,
                },
            )
            assert cross_link_create.status_code == 404

            # 7b. Tenant B Support & SecOps cannot view or mutate Tenant A escalations
            assert [x["id"] for x in (await support_b_client.get("/api/v1/support-dashboard/escalations")).json()["items"]] == []
            assert [x["id"] for x in (await secops_b_client.get("/api/v1/secops-dashboard/escalations")).json()["items"]] == []
            assert (await support_b_client.patch(f"/api/v1/support-dashboard/escalations/{esc1_id}", json={"assigned_owner": support_b_id})).status_code == 404
            assert (await secops_b_client.patch(f"/api/v1/secops-dashboard/escalations/{esc1_id}", json={"assigned_owner": secops_b_id})).status_code == 404

            # 7c. Clinic B Support agent cannot access or mutate Clinic A's escalation/ticket within same tenant
            clinic_b_list = await clinic_b_client.get("/api/v1/support-dashboard/escalations")
            assert clinic_b_list.status_code == 200
            assert esc2_id not in {item["id"] for item in clinic_b_list.json()["items"]}
            assert (await clinic_b_client.patch(f"/api/v1/support-dashboard/escalations/{esc2_id}", json={"note": "Unauthorized clinic B note"})).status_code == 404
            assert (await clinic_b_client.get(f"/api/v1/support-dashboard/tickets/{t2_id}")).status_code == 404

            # 8. Safe, Idempotent Migration Integrity (never deletes legacy records; refuses non-test DBs)
            await db["escalations"].insert_one({
                "id": legacy_esc_id,
                "tenant_id": tenant_a,
                "original_ticket_id": legacy_ticket_id,
                "destination_team": "Engineering",
                "status": "PENDING",
                "reason": "Legacy collection escalation record",
                "created_at": now,
            })

            mig_1 = await migrate_legacy_escalations_to_support_escalations(db, tenant_id=tenant_a)
            assert mig_1["migrated"] >= 1
            assert await db["escalations"].find_one({"id": legacy_esc_id}) is not None  # Legacy record preserved!
            migrated_doc = await db["support_escalations"].find_one({"tenant_id": tenant_a, "id": legacy_esc_id})
            assert migrated_doc is not None
            assert migrated_doc["migrated_from"] == "escalations"

            # Second migration run is strictly idempotent (0 new inserts, 0 duplicates)
            mig_2 = await migrate_legacy_escalations_to_support_escalations(db, tenant_id=tenant_a)
            assert mig_2["migrated"] == 0
            assert await db["support_escalations"].count_documents({"tenant_id": tenant_a, "original_ticket_id": legacy_ticket_id}) == 1

            # Safety guard refuses non-test DBs
            with pytest.raises(RuntimeError, match="non-test database"):
                await migrate_legacy_escalations_to_support_escalations(SimpleNamespace(name="kaizentrix_care_dev"))
    finally:
        await db["users"].delete_many({"id": {"$in": [patient_a_id, support_a_id, secops_a_id, support_b_id, secops_b_id, support_clinic_b_id]}})
        await db["user_sessions"].delete_many({"user_id": {"$in": [patient_a_id, support_a_id, secops_a_id, support_b_id, secops_b_id, support_clinic_b_id]}})
        await db["support_tickets"].delete_many({"id": {"$in": created_ticket_ids}})
        await db["support_ticket_events"].delete_many({"ticket_id": {"$in": created_ticket_ids}})
        await db["support_escalations"].delete_many({"id": {"$in": created_escalation_ids + [legacy_esc_id]}})
        await db["escalations"].delete_many({"id": legacy_esc_id})
        await db["secops_incidents"].delete_many({"id": {"$in": created_incident_ids}})
        await db["secops_incident_events"].delete_many({"incident_id": {"$in": created_incident_ids}})
