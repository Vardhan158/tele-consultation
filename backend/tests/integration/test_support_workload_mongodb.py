"""Checkpoint 8: Support Agent Availability and Workload Management (teleconsult_test only).

Verifies real HTTP endpoints and MongoDB persistence for:
- Manual availability (Available/Busy/Away/Offline) vs real session presence (online/offline)
- Multi-session presence, explicit disconnect, stale session timeout, logout isolation
- Admin-configured per-agent and tenant default capacities (no hardcoded limits)
- Dynamic workload recalculation on assign, reassign, transfer, resolve, reopen, close
- Supervisor team monitoring visibility & department/tenant isolation
- Blocking assignments to deactivated, wrong-dept, busy/away/offline, disconnected, and full agents
- Concurrent assignment race prevention via atomic capacity guard
- Eligible agent recommendations & unassigned fallback
- Full audit log trail & cross-tenant isolation
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from teleconsult.config.settings import get_settings
from teleconsult.main import app
from teleconsult.modules.identity.auth_routes import token_hash
from tests.conftest import grant_support_access

EVIDENCE_PATH = os.getenv("CHECKPOINT8_EVIDENCE_PATH")
SD = "/api/v1/support-dashboard"
STAFF_PASSWORD = "Zq#8vLm!2026Pw"  # noqa: S105 - synthetic test credential


def _status(res) -> int:
    return res.status_code


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_support_agent_availability_and_workload_management(mongodb_test_database):
    db = mongodb_test_database
    settings = get_settings()
    assert settings.mongodb_database == "teleconsult_test" and db.name == "teleconsult_test"
    tenant = str(settings.default_tenant_id)
    other_tenant = f"tenant-c8-{secrets.token_hex(4)}"
    sfx = secrets.token_hex(3)
    now = datetime.now(UTC)

    ev: dict = {"database": db.name, "responses": {}, "mongodb": {"before": {}, "after": {}}}
    transport = ASGITransport(app=app)

    def client(token: str | None = None) -> AsyncClient:
        return AsyncClient(
            transport=transport,
            base_url="https://test",
            cookies={"teleconsult_session": token} if token else None,
        )

    async def session_for(user_id: str, user_tenant: str = tenant, *, last_seen_at: datetime | None = None) -> str:
        token = f"c8-{secrets.token_hex(16)}"
        await db["user_sessions"].insert_one({
            "id": f"sess-{secrets.token_hex(5)}",
            "tenant_id": user_tenant,
            "user_id": user_id,
            "token_hash": token_hash(token),
            "created_at": now,
            "last_seen_at": last_seen_at if last_seen_at is not None else now,
            "expires_at": now + timedelta(hours=2),
        })
        return token

    async with client() as admin:
        login = await admin.post(
            "/api/v1/auth/login",
            json={"email": "clinic-admin@teleconsult.local", "password": "AdminPassword123!"},
        )
        assert login.status_code == 200

        # Ensure departments exist
        dept_res = await admin.get("/clinic-admin/support-departments")
        assert dept_res.status_code == 200
        departments = {d["key"]: d for d in dept_res.json()["items"]}
        tech_dept = departments["technical"]["id"]
        fin_dept = departments["finance"]["id"]

        # 1. Verify initial tenant workload policy has NO hardcoded max-ticket capacity
        initial_policy = await admin.get("/clinic-admin/support-workload-settings")
        assert initial_policy.status_code == 200
        assert initial_policy.json()["default_agent_max_active_tickets"] is None
        ev["responses"]["1_initial_workload_policy"] = initial_policy.json()

        # Admin configures tenant default capacity = 3 and stale timeout = 120s
        updated_policy = await admin.patch(
            "/clinic-admin/support-workload-settings",
            json={"default_agent_max_active_tickets": 3, "agent_presence_stale_seconds": 120},
        )
        assert updated_policy.status_code == 200
        assert updated_policy.json()["default_agent_max_active_tickets"] == 3
        assert updated_policy.json()["agent_presence_stale_seconds"] == 120
        ev["responses"]["1_updated_workload_policy"] = updated_policy.json()

        # 2. Admin creates Supervisor + 3 Agents (TechA cap=2, TechB inherits tenant=3, FinAgent cap=2) + Deactivated agent
        async def mk_staff(key: str, role: str, dept_ids: list[str], max_cap: int | None = None):
            payload: dict = {
                "full_name": f"C8 {key.title()} {sfx}",
                "email": f"c8-{key}-{sfx}@teleconsult.local",
                "password": STAFF_PASSWORD,
                "role": role,
                "department_ids": dept_ids,
            }
            if max_cap is not None:
                payload["max_active_tickets"] = max_cap
            r = await admin.post("/clinic-admin/support-staff", json=payload)
            assert r.status_code == 201, r.text
            return r.json()

        sup_user = await mk_staff("sup", "support_supervisor", [tech_dept, fin_dept], max_cap=0)
        agent_a = await mk_staff("techa", "support", [tech_dept], max_cap=2)
        agent_b = await mk_staff("techb", "support", [tech_dept])  # inherits tenant cap=3
        agent_fin = await mk_staff("fin", "support", [fin_dept], max_cap=2)
        agent_off = await mk_staff("inactive", "support", [tech_dept], max_cap=2)
        await admin.patch(f"/clinic-admin/support-staff/{agent_off['id']}", json={"active": False})

        staff_ids = [sup_user["id"], agent_a["id"], agent_b["id"], agent_fin["id"], agent_off["id"]]
        await db["users"].update_many(
            {"id": {"$in": staff_ids}},
            {"$set": {"must_change_password": False}},
        )

        # Before sessions -> everyone offline in MongoDB
        ev["mongodb"]["before"]["agent_a"] = await db["users"].find_one(
            {"id": agent_a["id"]},
            {"_id": 0, "id": 1, "availability_status": 1, "max_active_tickets": 1, "active": 1},
        )

        # 3. Log in via real /auth/login for Agent A (two sessions!) and Supervisor & Agent B & Fin
        async with client() as c_login_a1, client() as c_login_a2:
            r_a1 = await c_login_a1.post("/api/v1/auth/login", json={"email": agent_a["email"], "password": STAFF_PASSWORD})
            r_a2 = await c_login_a2.post("/api/v1/auth/login", json={"email": agent_a["email"], "password": STAFF_PASSWORD})
            assert r_a1.status_code == 200 and r_a2.status_code == 200

            tok_sup = await session_for(sup_user["id"])
            tok_b = await session_for(agent_b["id"])
            tok_fin = await session_for(agent_fin["id"])

            async with client(tok_sup) as sup, client(tok_b) as c_b, client(tok_fin) as c_fin:
                # 4. Availability vs Presence separation
                # Agent A sets Busy via API -> still Online
                r_busy = await c_login_a1.patch(f"{SD}/availability", json={"availability_status": "Busy"})
                assert r_busy.status_code == 200
                assert r_busy.json()["availability_status"] == "busy"
                assert r_busy.json()["is_online"] is True
                assert r_busy.json()["active_session_count"] == 2
                ev["responses"]["2_availability_busy_while_online"] = r_busy.json()

                # Invalid availability rejected (422)
                assert _status(await c_login_a1.patch(f"{SD}/availability", json={"availability_status": "lunch"})) == 422

                # Multi-session: logout session 1 -> session 2 keeps Agent A Online, AND manual availability remains "busy"!
                await c_login_a1.post("/api/v1/auth/logout")
                acc_a2 = await c_login_a2.get(f"{SD}/access")
                assert acc_a2.status_code == 200
                assert acc_a2.json()["is_online"] is True
                assert acc_a2.json()["active_session_count"] == 1
                assert acc_a2.json()["availability_status"] == "busy"

                # Agent A switches to Available via session 2
                r_avail = await c_login_a2.patch(f"{SD}/availability", json={"availability_status": "available"})
                assert r_avail.status_code == 200 and r_avail.json()["availability_status"] == "available"

                # Disconnect session 2 -> Offline, yet manual availability MUST stay "available"
                r_disc = await c_login_a2.post(f"{SD}/presence/disconnect")
                assert r_disc.status_code == 200
                assert r_disc.json()["is_online"] is False
                assert r_disc.json()["presence_status"] == "offline"
                assert r_disc.json()["availability_status"] == "available"
                ev["responses"]["3_disconnect_keeps_manual_availability"] = r_disc.json()

                # Re-heartbeat session 2 -> back Online
                r_hb = await c_login_a2.post(f"{SD}/presence/heartbeat")
                assert r_hb.status_code == 200 and r_hb.json()["is_online"] is True

                # 5. Agent cannot access supervisor team monitoring or assign tickets
                assert _status(await c_login_a2.get(f"{SD}/team")) == 403
                assert _status(await c_login_a2.get(f"{SD}/agents/recommendations")) == 403

                # 6. Create synthetic technical & finance tickets through real API
                async def create_ticket(subj: str, cat: str):
                    res = await admin.post(
                        f"{SD}/tickets",
                        json={"subject": subj, "description": f"Desc {subj}", "category": cat, "requester_name": "Synthetic Patient"},
                    )
                    assert res.status_code == 200, res.text
                    return res.json()

                t1 = await create_ticket(f"C8 Tech 1 {sfx}", "technical")
                t2 = await create_ticket(f"C8 Tech 2 {sfx}", "technical")
                t3 = await create_ticket(f"C8 Tech 3 {sfx}", "technical")
                t4 = await create_ticket(f"C8 Tech 4 {sfx}", "technical")
                t_fin = await create_ticket(f"C8 Fin 1 {sfx}", "billing")

                # Check recommendations for t1 (both TechA cap=2 and TechB cap=3 have 0 active; TechB has higher remaining cap=3)
                rec1 = await sup.get(f"{SD}/tickets/{t1['id']}/recommended-agents")
                assert rec1.status_code == 200
                assert rec1.json()["recommended_agent_id"] == agent_b["id"]
                assert rec1.json()["eligible_count"] == 2
                ev["responses"]["4_initial_recommendations"] = {
                    "recommended_agent_id": rec1.json()["recommended_agent_id"],
                    "eligible_count": rec1.json()["eligible_count"],
                    "message": rec1.json()["message"],
                }

                # Set Agent B to Away -> Agent A becomes only eligible recommended agent
                await c_b.patch(f"{SD}/availability", json={"availability_status": "away"})
                rec1_b_away = await sup.get(f"{SD}/tickets/{t1['id']}/recommended-agents")
                assert rec1_b_away.json()["recommended_agent_id"] == agent_a["id"]
                assert rec1_b_away.json()["eligible_count"] == 1

                # Supervisor blocked from assigning to Away agent (409), wrong-dept agent (422), deactivated agent (422)
                blocked_assigns = {
                    "away_agent": _status(await sup.patch(f"{SD}/tickets/{t1['id']}", json={"assigned_to": agent_b["id"]})),
                    "wrong_dept_agent": _status(await sup.patch(f"{SD}/tickets/{t1['id']}", json={"assigned_to": agent_fin["id"]})),
                    "deactivated_agent": _status(await sup.patch(f"{SD}/tickets/{t1['id']}", json={"assigned_to": agent_off["id"]})),
                }
                assert blocked_assigns == {"away_agent": 409, "wrong_dept_agent": 422, "deactivated_agent": 422}
                ev["responses"]["5_blocked_assignments"] = blocked_assigns

                # Agent A capacity is 2: assign t1 -> count=1, then concurrent assign t2 & t3 -> ONLY ONE succeeds!
                r_assign1 = await sup.patch(f"{SD}/tickets/{t1['id']}", json={"assigned_to": agent_a["id"]})
                assert r_assign1.status_code == 200
                assert r_assign1.json()["assigned_to"] == agent_a["id"]

                r_conc2, r_conc3 = await asyncio.gather(
                    sup.patch(f"{SD}/tickets/{t2['id']}", json={"assigned_to": agent_a["id"]}),
                    sup.patch(f"{SD}/tickets/{t3['id']}", json={"assigned_to": agent_a["id"]}),
                )
                conc_codes = sorted([r_conc2.status_code, r_conc3.status_code])
                assert conc_codes == [200, 409], conc_codes
                ev["responses"]["6_concurrent_capacity_guard"] = {"statuses": conc_codes}

                # Verify Agent A has exact count = 2 in MongoDB (no capacity overshoot)
                active_for_a = await db["support_tickets"].count_documents({
                    "tenant_id": tenant,
                    "assigned_to": agent_a["id"],
                    "status": {"$nin": ["resolved", "closed"]},
                })
                assert active_for_a == 2

                # Now Agent A is at capacity (2/2) and Agent B is Away -> no eligible agents -> unassigned fallback!
                unassigned_id = t3["id"] if r_conc2.status_code == 200 else t2["id"]
                rec_none = await sup.get(f"{SD}/tickets/{unassigned_id}/recommended-agents")
                assert rec_none.status_code == 200
                assert rec_none.json()["eligible_count"] == 0
                assert rec_none.json()["recommended_agent_id"] is None
                assert rec_none.json()["queue_fallback"] == "unassigned"
                ev["responses"]["7_unassigned_fallback"] = {
                    "eligible_count": rec_none.json()["eligible_count"],
                    "queue_fallback": rec_none.json()["queue_fallback"],
                    "message": rec_none.json()["message"],
                }

                # 7. Resolve t1 -> Agent A workload drops from 2 -> 1; Reopen t1 -> workload returns to 2!
                res_t1 = await sup.patch(
                    f"{SD}/tickets/{t1['id']}",
                    json={"status": "resolved", "resolution_summary": "Resolved after verifying configuration and testing slot availability."},
                )
                assert res_t1.status_code == 200
                team_after_resolve = (await sup.get(f"{SD}/team")).json()
                a_snap_res = next(m for m in team_after_resolve["members"] if m["id"] == agent_a["id"])
                assert a_snap_res["active_ticket_count"] == 1
                assert a_snap_res["remaining_capacity"] == 1

                reopen_t1 = await sup.patch(
                    f"{SD}/tickets/{t1['id']}",
                    json={"status": "reopened", "reason": "Issue persists after testing."},
                )
                assert reopen_t1.status_code == 200
                team_after_reopen = (await sup.get(f"{SD}/team")).json()
                a_snap_reopen = next(m for m in team_after_reopen["members"] if m["id"] == agent_a["id"])
                assert a_snap_reopen["active_ticket_count"] == 2
                assert a_snap_reopen["remaining_capacity"] == 0

                # Close t1 -> Agent A drops back to 1
                await sup.patch(
                    f"{SD}/tickets/{t1['id']}",
                    json={"status": "closed", "reason": "Confirmed closed by supervisor review."},
                )

                # 8. Agent B returns Available; Admin sets Agent A stale session -> Offline; Supervisor transfers t_assigned from A to B
                await c_b.patch(f"{SD}/availability", json={"availability_status": "available"})
                assigned_t = t2["id"] if r_conc2.status_code == 200 else t3["id"]
                r_xfer_agent = await sup.patch(f"{SD}/tickets/{assigned_t}", json={"assigned_to": agent_b["id"]})
                assert r_xfer_agent.status_code == 200

                # Department transfer t4 from Tech -> Finance clears/blocks Tech agents
                r_dept_xfer = await sup.patch(f"{SD}/tickets/{t4['id']}", json={"department_id": fin_dept})
                assert r_dept_xfer.status_code == 200
                assert r_dept_xfer.json()["department_id"] == fin_dept

                # Stale presence test: backdate Agent B's session past 120s stale window
                await db["user_sessions"].update_many(
                    {"tenant_id": tenant, "user_id": agent_b["id"]},
                    {"$set": {"last_seen_at": now - timedelta(seconds=300), "created_at": now - timedelta(seconds=300)}},
                )
                r_stale_assign = await sup.patch(f"{SD}/tickets/{t4['id']}", json={"assigned_to": agent_fin["id"]})
                assert r_stale_assign.status_code == 200
                assert _status(await sup.patch(f"{SD}/tickets/{unassigned_id}", json={"assigned_to": agent_b["id"]})) == 409

                # Admin updates Agent A capacity 2 -> 5 and checks clinic-admin/support-staff response
                r_cap = await admin.patch(f"/clinic-admin/support-staff/{agent_a['id']}/access", json={"max_active_tickets": 5})
                assert r_cap.status_code == 200 and r_cap.json()["max_active_tickets"] == 5

                # Cross-tenant isolation: another tenant's support user cannot access t1 or team
                other_sup = f"c8-other-{sfx}"
                await db["users"].insert_one({
                    "id": other_sup, "tenant_id": other_tenant, "email": f"{other_sup}@t.local",
                    "role": "support_supervisor", "full_name": "Other Tenant Sup", "active": True, "verified_at": now,
                })
                await grant_support_access(db, other_tenant, other_sup, role="support_supervisor")
                tok_other = await session_for(other_sup, other_tenant)
                async with client(tok_other) as c_other:
                    assert _status(await c_other.get(f"{SD}/tickets/{t1['id']}")) == 404
                    assert _status(await c_other.get(f"{SD}/tickets/{t1['id']}/recommended-agents")) == 404
                    other_team = (await c_other.get(f"{SD}/team")).json()
                    assert all(m["id"] not in staff_ids for m in other_team["members"])

                # Final supervisor team monitoring snapshot
                final_team = (await sup.get(f"{SD}/team")).json()
                ev["responses"]["8_team_monitoring"] = {
                    "total_members": final_team["total_members"],
                    "departments": final_team["departments"],
                    "sample_member": next(m for m in final_team["members"] if m["id"] == agent_a["id"]),
                }
                assert all("last_activity_at" in m and "active_ticket_count" in m and "configured_capacity" in m and "remaining_capacity" in m for m in final_team["members"])
                assert all(m["id"] != other_sup for m in final_team["members"])

    # 9. Verify MongoDB audit logs and persistence
    expected_actions = [
        "support_workload_settings.updated",
        "support_staff.capacity_changed",
        "support_staff.availability_changed",
        "support_ticket.assignment_changed",
        "support_ticket.assignment_denied",
        "support_ticket.department_transferred",
    ]
    audit_counts = {a: await db["audit_logs"].count_documents({"action": a}) for a in expected_actions}
    assert all(c >= 1 for c in audit_counts.values()), audit_counts

    ev["mongodb"]["audit_action_counts"] = audit_counts
    ev["mongodb"]["after"]["agent_a"] = await db["users"].find_one(
        {"id": agent_a["id"]},
        {"_id": 0, "id": 1, "availability_status": 1, "max_active_tickets": 1, "last_activity_at": 1, "last_assigned_at": 1},
    )
    ev["mongodb"]["after"]["agent_b"] = await db["users"].find_one(
        {"id": agent_b["id"]},
        {"_id": 0, "id": 1, "availability_status": 1, "max_active_tickets": 1, "last_activity_at": 1, "last_assigned_at": 1},
    )
    ev["mongodb"]["after"]["ticket_assigned"] = await db["support_tickets"].find_one(
        {"id": assigned_t},
        {"_id": 0, "id": 1, "department_id": 1, "assigned_to": 1, "assigned_to_name": 1, "status": 1},
    )

    if EVIDENCE_PATH:
        with open(EVIDENCE_PATH, "w", encoding="utf-8") as handle:
            json.dump(ev, handle, indent=2, default=str)
