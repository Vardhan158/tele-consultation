"""Checkpoint 7: Support Supervisor role and department-based permissions (teleconsult_test only).

Every scenario goes through the real HTTP API against MongoDB with synthetic records.
"""

import json
import os
import secrets
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from teleconsult.config.settings import get_settings
from teleconsult.main import app
from teleconsult.modules.consultation import signaling
from teleconsult.modules.identity.auth_routes import token_hash
from tests.conftest import grant_support_access

EVIDENCE_PATH = os.getenv("CHECKPOINT7_EVIDENCE_PATH")
SD = "/api/v1/support-dashboard"
STAFF_PASSWORD = "Zq#8vLm!2026Pw"  # noqa: S105 - synthetic test credential


def _status(response) -> int:
    return response.status_code


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_support_supervisor_and_department_permissions(mongodb_test_database, monkeypatch):
    db = mongodb_test_database
    settings = get_settings()
    assert settings.mongodb_database == "teleconsult_test" and db.name == "teleconsult_test"
    tenant = str(settings.default_tenant_id)
    other_tenant = f"tenant-c7-{secrets.token_hex(4)}"
    sfx = secrets.token_hex(3)
    now = datetime.now(UTC)
    ev: dict = {"database": db.name, "responses": {}, "mongodb": {}}
    transport = ASGITransport(app=app)

    # Signaling sockets are observed through the real disconnect helper.
    socket_owner: dict[str, str] = {}

    async def get_session(sid):
        return {"user_id": socket_owner[sid]}

    socket_disconnect = AsyncMock()
    monkeypatch.setattr(signaling, "_rooms", {})
    monkeypatch.setattr(signaling.sio, "get_session", get_session)
    monkeypatch.setattr(signaling.sio, "disconnect", socket_disconnect)

    def client(token: str | None = None) -> AsyncClient:
        return AsyncClient(transport=transport, base_url="https://test",
                           cookies={"teleconsult_session": token} if token else None)

    async def session_for(user_id: str, user_tenant: str = tenant) -> str:
        token = f"c7-{secrets.token_hex(16)}"
        await db["user_sessions"].insert_one({"id": f"sess-{secrets.token_hex(5)}", "tenant_id": user_tenant,
                                              "user_id": user_id, "token_hash": token_hash(token),
                                              "expires_at": now + timedelta(hours=2)})
        return token

    async with client() as admin:
        login = await admin.post("/api/v1/auth/login", json={"email": "clinic-admin@teleconsult.local",
                                                             "password": "AdminPassword123!"})
        assert login.status_code == 200

        # ---- 1. Departments from MongoDB (defaults seeded once, configurable) -------------
        r = await admin.get("/clinic-admin/support-departments")
        assert r.status_code == 200
        departments = {d["key"]: d for d in r.json()["items"]}
        assert {"general", "technical", "finance", "clinical", "insurance", "security"} <= set(departments)
        dept = {k: v["id"] for k, v in departments.items()}
        ev["responses"]["1_departments"] = [
            {k: d[k] for k in ("key", "name", "ticket_categories", "modules", "active", "member_count")}
            for d in r.json()["items"]
        ]
        created = await admin.post("/clinic-admin/support-departments", json={
            "name": f"Pharmacy {sfx}", "ticket_categories": [f"pharmacy_{sfx}"],
            "modules": ["overview", "tickets", "escalations"]})
        assert created.status_code == 201, created.text
        dept_negative = {
            "duplicate_key": _status(await admin.post("/clinic-admin/support-departments", json={
                "name": f"Pharmacy {sfx}", "modules": ["tickets"]})),
            "category_already_routed": _status(await admin.post("/clinic-admin/support-departments", json={
                "name": f"Billing Copy {sfx}", "ticket_categories": ["billing"], "modules": ["tickets"]})),
            "unknown_module": _status(await admin.post("/clinic-admin/support-departments", json={
                "name": f"Bad {sfx}", "modules": ["superuser"]})),
            "deactivate_general": _status(await admin.patch(
                f"/clinic-admin/support-departments/{dept['general']}", json={"active": False})),
        }
        assert dept_negative == {"duplicate_key": 409, "category_already_routed": 409,
                                 "unknown_module": 422, "deactivate_general": 409}
        ev["responses"]["1_department_created"] = {"status": 201, "body": created.json()}
        ev["responses"]["1_department_negative"] = dept_negative

        # ---- 2. Administrators create supervisors and agents ---------------------------
        async def create_staff(key: str, role: str, keys: list[str]):
            return await admin.post("/clinic-admin/support-staff", json={
                "full_name": f"Synthetic {key.title()} Staff", "email": f"c7-{key}-{sfx}@teleconsult.local",
                "password": STAFF_PASSWORD, "role": role, "department_ids": [dept[k] for k in keys]})

        staff = {}
        for key, role, keys in (
            ("supervisor", "support_supervisor", ["technical", "finance"]),
            ("techagent", "support", ["technical"]),
            ("finagent", "support", ["finance"]),
            ("genagent", "support", ["general"]),
        ):
            r = await create_staff(key, role, keys)
            assert r.status_code == 201, r.text
            staff[key] = r.json()
        ev["responses"]["2_create_supervisor"] = {"status": 201, "body": {
            k: staff["supervisor"].get(k) for k in ("id", "role", "department_ids", "permissions_version",
                                                    "must_change_password")}}
        escalation = {
            "create_clinic_admin_role": _status(await create_staff("rogue", "clinic_admin", ["general"])),
            "create_admin_role": _status(await create_staff("rogue2", "admin", ["general"])),
            "create_without_department": _status(await admin.post("/clinic-admin/support-staff", json={
                "full_name": "No Dept", "email": f"c7-nodept-{sfx}@teleconsult.local",
                "password": STAFF_PASSWORD, "role": "support", "department_ids": []})),
            "create_unknown_department": _status(await admin.post("/clinic-admin/support-staff", json={
                "full_name": "Ghost Dept", "email": f"c7-ghost-{sfx}@teleconsult.local",
                "password": STAFF_PASSWORD, "role": "support", "department_ids": ["dept-does-not-exist"]})),
            "promote_to_clinic_admin": _status(await admin.patch(
                f"/clinic-admin/support-staff/{staff['techagent']['id']}/access", json={"role": "clinic_admin"})),
        }
        assert escalation == {"create_clinic_admin_role": 422, "create_admin_role": 422,
                              "create_without_department": 422, "create_unknown_department": 422,
                              "promote_to_clinic_admin": 422}
        ev["responses"]["2_privilege_escalation_blocked"] = escalation

        # Synthetic first-login completion, then sessions for each staff member.
        await db["users"].update_many({"id": {"$in": [s["id"] for s in staff.values()]}},
                                      {"$set": {"must_change_password": False}})
        tokens = {k: await session_for(v["id"]) for k, v in staff.items()}
        ids = {k: v["id"] for k, v in staff.items()}

        # Clinic-scoped supervisor and other-tenant supervisor (synthetic records).
        clinic_sup, other_sup = f"c7-clinicsup-{sfx}", f"c7-othersup-{sfx}"
        await db["users"].insert_many([
            {"id": clinic_sup, "tenant_id": tenant, "clinic_id": f"clinic-x-{sfx}", "email": f"{clinic_sup}@t.local",
             "role": "support", "full_name": "Clinic X Supervisor", "active": True, "verified_at": now},
            {"id": other_sup, "tenant_id": other_tenant, "email": f"{other_sup}@t.local",
             "role": "support", "full_name": "Other Tenant Supervisor", "active": True, "verified_at": now},
        ])
        await grant_support_access(db, tenant, clinic_sup)
        await grant_support_access(db, other_tenant, other_sup)
        tokens["clinic_sup"] = await session_for(clinic_sup)
        tokens["other_sup"] = await session_for(other_sup, other_tenant)

        # ---- 3. Tickets routed to departments (created through the API) ---------------
        async def admin_ticket(subject: str, description: str, category: str):
            r = await admin.post(f"{SD}/tickets", json={"subject": subject, "description": description,
                                                        "category": category, "requester_name": "Synthetic Requester"})
            assert r.status_code == 200, r.text
            return r.json()

        t_tech = await admin_ticket(f"Video call drops {sfx}", "The video consultation keeps dropping", "technical")
        t_fin = await admin_ticket(f"Refund for double charge {sfx}", "Payment taken twice for one visit", "billing")
        t_gen = await admin_ticket(f"General question {sfx}", "When are opening hours on Sunday", "general")
        assert t_tech["department_id"] == dept["technical"]
        assert t_fin["department_id"] == dept["finance"]
        assert t_gen["department_id"] == dept["general"]
        legacy_fin = f"SUP-C7-LEGACY-{sfx}"
        clinic_y_ticket = f"SUP-C7-CLINICY-{sfx}"
        foreign_ticket = f"SUP-C7-FOREIGN-{sfx}"
        await db["support_tickets"].insert_many([
            {"id": legacy_fin, "tenant_id": tenant, "requester_id": "synthetic", "category": "BILLING",
             "subject": "Legacy billing ticket", "status": "open", "priority": "medium", "created_at": now},
            {"id": clinic_y_ticket, "tenant_id": tenant, "clinic_id": f"clinic-y-{sfx}", "requester_id": "synthetic",
             "category": "technical", "department_id": dept["technical"], "subject": "Clinic Y ticket",
             "status": "open", "priority": "medium", "created_at": now},
            {"id": foreign_ticket, "tenant_id": other_tenant, "requester_id": "synthetic", "category": "technical",
             "subject": "Other tenant ticket", "status": "open", "priority": "medium", "created_at": now},
        ])
        ev["mongodb"]["3_ticket_routing"] = {
            t["id"]: (await db["support_tickets"].find_one({"id": t["id"]}, {"_id": 0, "department_id": 1, "category": 1}))
            for t in (t_tech, t_fin, t_gen)
        }

    async with (
        client(tokens["supervisor"]) as sup, client(tokens["techagent"]) as tech,
        client(tokens["finagent"]) as fin, client(tokens["genagent"]) as gen,
        client(tokens["clinic_sup"]) as clinic_sup_c, client(tokens["other_sup"]) as other_sup_c,
        client() as admin,
    ):
        await admin.post("/api/v1/auth/login", json={"email": "clinic-admin@teleconsult.local",
                                                     "password": "AdminPassword123!"})

        # ---- 4. Supervisor: department-scoped visibility, assignment, escalations ------
        access = (await sup.get(f"{SD}/access")).json()
        assert access["role"] == "support_supervisor"
        assert access["capabilities"]["can_assign"] is True
        assert access["capabilities"]["can_approve_refunds"] is False
        assert access["capabilities"]["can_view_clinical_records"] is False
        ev["responses"]["4_supervisor_access"] = access
        visible = {t["id"] for t in (await sup.get(f"{SD}/tickets?limit=100")).json()["items"]}
        assert {t_tech["id"], t_fin["id"], legacy_fin} <= visible
        assert t_gen["id"] not in visible and foreign_ticket not in visible
        sup_results = {
            "view_other_department_ticket": _status(await sup.get(f"{SD}/tickets/{t_gen['id']}")),
            "assign_in_department": _status(await sup.patch(f"{SD}/tickets/{t_tech['id']}", json={"assigned_to": ids["techagent"]})),
            "assign_finance_ticket": _status(await sup.patch(f"{SD}/tickets/{t_fin['id']}", json={"assigned_to": ids["finagent"]})),
            "assign_member_of_other_department": _status(await sup.patch(f"{SD}/tickets/{t_tech['id']}", json={"assigned_to": ids["genagent"]})),
            "assign_non_staff_user": _status(await sup.patch(f"{SD}/tickets/{t_tech['id']}", json={"assigned_to": "test-clinic-admin"})),
            "assign_other_department_ticket": _status(await sup.patch(f"{SD}/tickets/{t_gen['id']}", json={"assigned_to": ids["techagent"]})),
            "approve_refund": _status(await sup.post(f"{SD}/refunds/RFD-NONE/decision", json={"decision": "approve", "reason": "Not allowed"})),
            "change_sla_config": _status(await sup.patch(f"{SD}/sla-config", json={})),
            "patient_records_module": _status(await sup.get(f"{SD}/patients")),
            "manage_staff": _status(await sup.get("/clinic-admin/support-staff")),
            "create_department": _status(await sup.post("/clinic-admin/support-departments", json={"name": "x", "modules": ["tickets"]})),
            "team_monitoring": _status(await sup.get(f"{SD}/team")),
        }
        assert sup_results == {
            "view_other_department_ticket": 404, "assign_in_department": 200, "assign_finance_ticket": 200,
            "assign_member_of_other_department": 422, "assign_non_staff_user": 422,
            "assign_other_department_ticket": 404, "approve_refund": 403, "change_sla_config": 403,
            "patient_records_module": 403, "manage_staff": 403, "create_department": 403, "team_monitoring": 200,
        }
        ev["responses"]["4_supervisor_matrix"] = sup_results
        team = (await sup.get(f"{SD}/team")).json()
        member_ids = {m["id"] for m in team["members"]}
        assert {ids["supervisor"], ids["techagent"], ids["finagent"]} <= member_ids and ids["genagent"] not in member_ids
        assert next(m for m in team["members"] if m["id"] == ids["techagent"])["open_assigned_tickets"] == 1
        ev["responses"]["4_team"] = team

        # ---- 5. Agents: authorised departments and assigned tickets only ---------------
        tech_access = (await tech.get(f"{SD}/access")).json()
        assert tech_access["capabilities"]["can_assign"] is False
        tech_visible = {t["id"] for t in (await tech.get(f"{SD}/tickets?limit=100")).json()["items"]}
        assert tech_visible == {t_tech["id"]}
        escalation_create = await tech.post(f"{SD}/escalations", json={
            "original_ticket_id": t_tech["id"], "escalation_category": "video_infrastructure",
            "destination_team": "Technical Operations", "reason": "Synthetic outage",
            "impact_description": "Synthetic impact"})
        agent_results = {
            "reply_own_ticket": _status(await tech.post(f"{SD}/tickets/{t_tech['id']}/replies", json={"message": "Looking into it"})),
            "update_status_own_ticket": _status(await tech.patch(f"{SD}/tickets/{t_tech['id']}", json={"status": "waiting_for_user", "reason": "Requesting diagnostic logs"})),
            "reassign_own_ticket": _status(await tech.patch(f"{SD}/tickets/{t_tech['id']}", json={"assigned_to": ids["supervisor"]})),
            "transfer_department": _status(await tech.patch(f"{SD}/tickets/{t_tech['id']}", json={"department_id": dept["general"]})),
            "view_unassigned_department_ticket": _status(await tech.get(f"{SD}/tickets/{legacy_fin}")),
            "view_finance_ticket": _status(await tech.get(f"{SD}/tickets/{t_fin['id']}")),
            "create_escalation_own_ticket": _status(escalation_create),
            "manage_escalation": _status(await tech.patch(f"{SD}/escalations/{escalation_create.json().get('id')}", json={"status": "ACCEPTED"})),
            "team_monitoring": _status(await tech.get(f"{SD}/team")),
            "payments_module": _status(await tech.get(f"{SD}/payments")),
            "video_module": _status(await tech.get(f"{SD}/video-sessions")),
            "create_ticket_other_department": _status(await tech.post(f"{SD}/tickets", json={
                "subject": "Refund please", "description": "Charged twice on billing", "category": "billing"})),
            "finance_agent_payments_module": _status(await fin.get(f"{SD}/payments")),
            "general_agent_patients_module": _status(await gen.get(f"{SD}/patients")),
        }
        assert agent_results == {
            "reply_own_ticket": 200, "update_status_own_ticket": 200, "reassign_own_ticket": 403,
            "transfer_department": 403, "view_unassigned_department_ticket": 404, "view_finance_ticket": 404,
            "create_escalation_own_ticket": 200, "manage_escalation": 403, "team_monitoring": 403,
            "payments_module": 403, "video_module": 200, "create_ticket_other_department": 403,
            "finance_agent_payments_module": 200, "general_agent_patients_module": 200,
        }
        ev["responses"]["5_agent_matrix"] = agent_results
        sup_esc = await sup.patch(f"{SD}/escalations/{escalation_create.json()['id']}", json={"status": "ACCEPTED"})
        assert sup_esc.status_code == 200
        ev["responses"]["5_supervisor_manages_escalation"] = {"status": 200, "escalation_status": sup_esc.json()["status"]}

        # Clinical fields never reach support-desk roles; administrators keep them.
        patient_id = f"c7-patient-{sfx}"
        await db["patients"].insert_one({"id": patient_id, "user_id": patient_id, "tenant_id": tenant,
                                         "full_name": "Synthetic Patient", "allergies": ["penicillin"],
                                         "blood_group": "O+", "medications": ["synthetic"]})
        gen_patient = (await gen.get(f"{SD}/patients/{patient_id}")).json()["profile"]
        admin_patient = (await admin.get(f"{SD}/patients/{patient_id}")).json()["profile"]
        assert "allergies" not in gen_patient and "blood_group" not in gen_patient and "medications" not in gen_patient
        assert admin_patient["allergies"] == ["penicillin"]
        ev["responses"]["5_patient_profile_agent_keys"] = sorted(gen_patient)

        # ---- 6. Department transfer by supervisor ---------------------------------------
        transfer = await sup.patch(f"{SD}/tickets/{t_tech['id']}", json={"department_id": dept["general"]})
        assert transfer.status_code == 200, transfer.text
        moved = transfer.json()
        assert moved["department_id"] == dept["general"] and moved["assigned_to"] is None
        transfer_checks = {
            "supervisor_after_transfer": _status(await sup.get(f"{SD}/tickets/{t_tech['id']}")),
            "previous_assignee_after_transfer": _status(await tech.get(f"{SD}/tickets/{t_tech['id']}")),
            "admin_can_assign_general_agent": _status(await admin.patch(f"{SD}/tickets/{t_tech['id']}", json={"assigned_to": ids["genagent"]})),
            "general_agent_sees_ticket": _status(await gen.get(f"{SD}/tickets/{t_tech['id']}")),
        }
        assert transfer_checks == {"supervisor_after_transfer": 404, "previous_assignee_after_transfer": 404,
                                   "admin_can_assign_general_agent": 200, "general_agent_sees_ticket": 200}
        ev["responses"]["6_transfer"] = {"status": 200, "department_id": moved["department_id"],
                                        "assigned_to": moved["assigned_to"], **transfer_checks}

        # ---- 7. Tenant and clinic isolation ------------------------------------------
        isolation = {
            "clinic_supervisor_other_clinic_ticket": _status(await clinic_sup_c.get(f"{SD}/tickets/{clinic_y_ticket}")),
            "other_tenant_supervisor_ticket": _status(await other_sup_c.get(f"{SD}/tickets/{t_fin['id']}")),
            "home_supervisor_foreign_ticket": _status(await sup.get(f"{SD}/tickets/{foreign_ticket}")),
            "other_tenant_assign": _status(await other_sup_c.patch(f"{SD}/tickets/{t_fin['id']}", json={"assigned_to": other_sup})),
        }
        assert isolation == {"clinic_supervisor_other_clinic_ticket": 404, "other_tenant_supervisor_ticket": 404,
                             "home_supervisor_foreign_ticket": 404, "other_tenant_assign": 404}
        other_visible = {t["id"] for t in (await other_sup_c.get(f"{SD}/tickets?limit=100")).json()["items"]}
        assert other_visible == {foreign_ticket}
        ev["responses"]["7_isolation"] = isolation

        # ---- 8. Permission changes apply to existing sessions and sockets --------------
        # (a) Department change: finance agent moved to General — same session, new scope.
        signaling._rooms["consultation:c7-fin"] = {"sid-finagent"}
        socket_owner["sid-finagent"] = ids["finagent"]
        before = (await fin.get(f"{SD}/access")).json()["permissions_version"]
        change = await admin.patch(f"/clinic-admin/support-staff/{ids['finagent']}/access",
                                   json={"department_ids": [dept["general"]]})
        assert change.status_code == 200, change.text
        body = change.json()
        assert body["sessions_revoked"] is False and t_fin["id"] in body["unassigned_ticket_ids"]
        after_access = (await fin.get(f"{SD}/access")).json()
        dept_change = {
            "same_session_payments": _status(await fin.get(f"{SD}/payments")),
            "same_session_patients": _status(await fin.get(f"{SD}/patients")),
            "same_session_previous_ticket": _status(await fin.get(f"{SD}/tickets/{t_fin['id']}")),
            "permissions_version_before": before,
            "permissions_version_after": after_access["permissions_version"],
            "socket_disconnected": socket_disconnect.await_args_list[-1].args[0] if socket_disconnect.await_args_list else None,
        }
        assert dept_change == {"same_session_payments": 403, "same_session_patients": 200,
                               "same_session_previous_ticket": 404, "permissions_version_before": before,
                               "permissions_version_after": before + 1, "socket_disconnected": "sid-finagent"}
        ev["responses"]["8a_department_change"] = {"api": body, **dept_change}

        # (b) Role change: tech agent promoted to supervisor — sessions and sockets revoked.
        signaling._rooms["consultation:c7-tech"] = {"sid-techagent"}
        socket_owner["sid-techagent"] = ids["techagent"]
        promote = await admin.patch(f"/clinic-admin/support-staff/{ids['techagent']}/access",
                                    json={"role": "support_supervisor"})
        assert promote.status_code == 200 and promote.json()["sessions_revoked"] is True
        role_change = {
            "old_session_access": _status(await tech.get(f"{SD}/access")),
            "socket_disconnected": socket_disconnect.await_args_list[-1].args[0],
            "revoked_sessions_in_mongodb": await db["user_sessions"].count_documents(
                {"user_id": ids["techagent"], "revoked_at": {"$exists": True}}),
        }
        assert role_change["old_session_access"] == 401 and role_change["socket_disconnected"] == "sid-techagent"
        assert role_change["revoked_sessions_in_mongodb"] >= 1
        new_token = await session_for(ids["techagent"])
        async with client(new_token) as tech_new:
            role_change["new_session_role"] = (await tech_new.get(f"{SD}/access")).json()["role"]
            role_change["new_session_team"] = _status(await tech_new.get(f"{SD}/team"))
        assert role_change["new_session_role"] == "support_supervisor" and role_change["new_session_team"] == 200
        ev["responses"]["8b_role_change"] = {"api": promote.json(), **role_change}

        # (c) Deactivating a department removes its tickets from existing sessions.
        assert legacy_fin in {t["id"] for t in (await sup.get(f"{SD}/tickets?limit=100")).json()["items"]}
        deactivate = await admin.patch(f"/clinic-admin/support-departments/{dept['finance']}", json={"active": False})
        assert deactivate.status_code == 200
        sup_after = {t["id"] for t in (await sup.get(f"{SD}/tickets?limit=100")).json()["items"]}
        assert legacy_fin not in sup_after
        ev["responses"]["8c_department_deactivated"] = {
            "status": 200, "supervisor_still_sees_legacy_finance_ticket": legacy_fin in sup_after}
        await admin.patch(f"/clinic-admin/support-departments/{dept['finance']}", json={"active": True})

        # (d) Deactivated account: existing session rejected.
        deact = await admin.patch(f"/clinic-admin/support-staff/{ids['genagent']}", json={"active": False})
        assert deact.status_code == 200
        ev["responses"]["8d_deactivated_session"] = _status(await gen.get(f"{SD}/access"))
        assert ev["responses"]["8d_deactivated_session"] in {401, 403}

        # ---- 9. Dashboard counts come from MongoDB for the caller's scope ----------------
        overview = (await sup.get(f"{SD}/overview")).json()
        scoped_count = await db["support_tickets"].count_documents({
            "tenant_id": tenant,
            "$or": [{"department_id": {"$in": [dept["technical"], dept["finance"]]}},
                    {"department_id": None, "category": {"$regex": "^(billing|payment|refund|technical|video_connection|video|availability)$", "$options": "i"}}],
            "status": {"$regex": "^(open|new|in_progress|waiting_for_user|escalated|reopened)$", "$options": "i"},
        })
        assert overview["kpis"]["open_tickets"] == scoped_count
        assert overview["scope"]["restricted"] is True
        ev["responses"]["9_supervisor_overview_kpis"] = {"kpis": overview["kpis"],
                                                         "department_summary": overview["department_summary"],
                                                         "mongodb_scoped_open_count": scoped_count}

    # ---- 10. Audit evidence ---------------------------------------------------------------
    actions = [
        "support_department.created", "support_department.updated", "support_staff.created",
        "support_staff.role_changed", "support_staff.departments_changed", "support_permissions.changed",
        "session.revoked_on_role_change", "support_ticket.assignment_changed", "support_ticket.department_transferred",
        "support_ticket.assignment_denied", "support_ticket.transfer_denied", "support_ticket.access_denied",
        "support.module.access_denied", "support_ticket.unassigned_on_access_change", "escalation.manage_denied",
        "support.sla_config.update_denied", "support_ticket.create_denied",
    ]
    counts = {a: await db["audit_logs"].count_documents({"action": a}) for a in actions}
    missing = [a for a, c in counts.items() if c == 0]
    assert not missing, missing
    ev["mongodb"]["audit_action_counts"] = counts
    sample = await db["audit_logs"].find_one({"action": "support_staff.role_changed", "target_id": ids["techagent"]}, {"_id": 0})
    ev["mongodb"]["audit_role_changed"] = sample
    ev["mongodb"]["audit_transfer"] = await db["audit_logs"].find_one(
        {"action": "support_ticket.department_transferred", "target_id": t_tech["id"]}, {"_id": 0})
    ev["mongodb"]["audit_denied_assignment"] = await db["audit_logs"].find_one(
        {"action": "support_ticket.assignment_denied", "metadata.reason": "assignee_not_in_ticket_department"}, {"_id": 0})
    ev["mongodb"]["user_finagent"] = await db["users"].find_one(
        {"id": ids["finagent"]}, {"_id": 0, "id": 1, "role": 1, "department_ids": 1, "permissions_version": 1,
                                  "permissions_updated_at": 1})
    ev["mongodb"]["user_techagent"] = await db["users"].find_one(
        {"id": ids["techagent"]}, {"_id": 0, "id": 1, "role": 1, "department_ids": 1, "permissions_version": 1})
    ev["mongodb"]["ticket_fin_after_access_change"] = await db["support_tickets"].find_one(
        {"id": t_fin["id"]}, {"_id": 0, "id": 1, "department_id": 1, "assigned_to": 1})

    if EVIDENCE_PATH:
        with open(EVIDENCE_PATH, "w", encoding="utf-8") as handle:
            json.dump(ev, handle, indent=2, default=str)
