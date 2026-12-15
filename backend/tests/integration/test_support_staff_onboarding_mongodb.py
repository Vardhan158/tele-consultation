import pytest
from httpx import ASGITransport, AsyncClient

from teleconsult.main import app


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_support_staff_creation_security_and_first_login_password_change(mongodb_test_database) -> None:
    """Verify unique email, password strength, no admin reuse, and forced first-login password change."""
    transport = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport, base_url="https://test") as admin_client,
        AsyncClient(transport=transport, base_url="https://test") as agent_client,
    ):
        assert (
            await admin_client.post(
                "/api/v1/auth/login",
                json={"email": "clinic-admin@teleconsult.local", "password": "AdminPassword123!"},
            )
        ).status_code == 200
        departments = (await admin_client.get("/clinic-admin/support-departments")).json()["items"]
        general_department_id = next(d["id"] for d in departments if d["key"] == "general")

        # 1. Reject reusing administrator's email
        reuse_email = await admin_client.post(
            "/clinic-admin/support-staff",
            json={
                "full_name": "Agent One",
                "email": "CLINIC-ADMIN@teleconsult.local",
                "mobile_number": "+919999999901",
                "department_ids": [general_department_id],
                "password": "StrongTemp#Password1",
            },
        )
        assert reuse_email.status_code == 409

        # 2. Reject reusing administrator's password
        reuse_pwd = await admin_client.post(
            "/clinic-admin/support-staff",
            json={
                "full_name": "Agent One",
                "email": "agent1@teleconsult.local",
                "mobile_number": "+919999999901",
                "department_ids": [general_department_id],
                "password": "AdminPassword123!",
            },
        )
        assert reuse_pwd.status_code == 422

        # 3. Reject weak passwords (missing special char / uppercase / containing email username)
        weak_pwd = await admin_client.post(
            "/clinic-admin/support-staff",
            json={
                "full_name": "Agent One",
                "email": "agent1@teleconsult.local",
                "mobile_number": "+919999999901",
                "department_ids": [general_department_id],
                "password": "password123",
            },
        )
        assert weak_pwd.status_code == 422

        name_in_pwd = await admin_client.post(
            "/clinic-admin/support-staff",
            json={
                "full_name": "Alex Morgan",
                "email": "alex.morgan@teleconsult.local",
                "mobile_number": "+919999999901",
                "department_ids": [general_department_id],
                "password": "Morgan#TempPassword1",
            },
        )
        assert name_in_pwd.status_code == 422

        # 4. Create Support Agent with valid unique email & strong initial password
        created_res = await admin_client.post(
            "/clinic-admin/support-staff",
            json={
                "full_name": "Alex Morgan",
                "email": "alex.support@teleconsult.local",
                "mobile_number": "+919999999901",
                "department_ids": [general_department_id],
                "password": "TempAgent#2026Pass!",
            },
        )
        assert created_res.status_code == 201, created_res.text
        created_body = created_res.json()
        assert "password_hash" not in created_body
        assert created_body["must_change_password"] is True

        # 5. Enforce unique email (case-insensitive duplicate rejected with 409)
        dup_res = await admin_client.post(
            "/clinic-admin/support-staff",
            json={
                "full_name": "Alex Duplicate",
                "email": "ALEX.SUPPORT@teleconsult.local",
                "mobile_number": "+919999999902",
                "department_ids": [general_department_id],
                "password": "Another#Strong2026!",
            },
        )
        assert dup_res.status_code == 409

        # 6. Support agent logs in for the first time -> must_change_password is True and workspace APIs are blocked
        login_res = await agent_client.post(
            "/api/v1/auth/login",
            json={"email": "alex.support@teleconsult.local", "password": "TempAgent#2026Pass!"},
        )
        assert login_res.status_code == 200
        assert login_res.json()["must_change_password"] is True

        me_res = await agent_client.get("/api/v1/auth/me")
        assert me_res.status_code == 200
        assert me_res.json()["must_change_password"] is True

        blocked_res = await agent_client.get("/api/v1/support-dashboard/tickets")
        assert blocked_res.status_code == 403

        # 7. Agent cannot set the same temporary password or a weak password
        same_pwd_res = await agent_client.post(
            "/api/v1/auth/change-password",
            json={
                "current_password": "TempAgent#2026Pass!",
                "new_password": "TempAgent#2026Pass!",
            },
        )
        assert same_pwd_res.status_code == 422

        # 8. Agent sets a new strong personal password -> must_change_password becomes False and Support Portal unlocks
        chg_res = await agent_client.post(
            "/api/v1/auth/change-password",
            json={
                "current_password": "TempAgent#2026Pass!",
                "new_password": "Personal#Strong99Pass!",
            },
        )
        assert chg_res.status_code == 200, chg_res.text
        assert chg_res.json()["must_change_password"] is False

        me_after = await agent_client.get("/api/v1/auth/me")
        assert me_after.json()["must_change_password"] is False

        unlocked_res = await agent_client.get("/api/v1/support-dashboard/tickets")
        assert unlocked_res.status_code == 200

        # 9. Deactivate the agent account -> Agent immediately loses API access via session revocation
        agent_id = created_body["id"]
        deact_res = await admin_client.patch(
            f"/clinic-admin/support-staff/{agent_id}",
            json={"active": False},
        )
        assert deact_res.status_code == 200, deact_res.text

        # Verify active session was revoked
        revoked_res = await agent_client.get("/api/v1/auth/me")
        assert revoked_res.status_code == 401

        revoked_dashboard_res = await agent_client.get("/api/v1/support-dashboard/tickets")
        assert revoked_dashboard_res.status_code == 401

        # 10. Reactivate the agent account -> Requires fresh login
        react_res = await admin_client.patch(
            f"/clinic-admin/support-staff/{agent_id}",
            json={"active": True},
        )
        assert react_res.status_code == 200, react_res.text

        still_revoked_res = await agent_client.get("/api/v1/support-dashboard/tickets")
        assert still_revoked_res.status_code == 401

        # 11. Fresh login restores access
        relogin_res = await agent_client.post(
            "/api/v1/auth/login",
            json={"email": "alex.support@teleconsult.local", "password": "Personal#Strong99Pass!"},
        )
        assert relogin_res.status_code == 200

        restored_res = await agent_client.get("/api/v1/support-dashboard/tickets")
        assert restored_res.status_code == 200
