"""Integration tests for Checkpoint 15 — Dynamic Multilingual Knowledge Base on MongoDB Atlas."""

import secrets
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from teleconsult.main import app
from teleconsult.modules.identity.auth_routes import token_hash
from tests.conftest import grant_support_access

TEST_TENANT = "tenant-cp15-e2e"


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_checkpoint15_multilingual_knowledge_base_mongodb(mongodb_test_database):
    db = mongodb_test_database
    now = datetime.now(UTC)
    sfx = secrets.token_hex(3)

    patient_id = f"pat-cp15-{sfx}"
    agent_id = f"agent-cp15-{sfx}"
    supervisor_id = f"sup-cp15-{sfx}"

    await db["users"].insert_many([
        {
            "id": patient_id,
            "user_id": patient_id,
            "tenant_id": TEST_TENANT,
            "full_name": f"Patient CP15 {sfx}",
            "email": f"pat15-{sfx}@teleconsult.local",
            "role": "patient",
            "verified_at": now,
            "created_at": now,
        },
        {
            "id": agent_id,
            "user_id": agent_id,
            "tenant_id": TEST_TENANT,
            "full_name": f"Agent CP15 {sfx}",
            "email": f"agent15-{sfx}@teleconsult.local",
            "role": "support",
            "active": True,
            "created_at": now,
        },
        {
            "id": supervisor_id,
            "user_id": supervisor_id,
            "tenant_id": TEST_TENANT,
            "full_name": f"Supervisor CP15 {sfx}",
            "email": f"sup15-{sfx}@teleconsult.local",
            "role": "clinic_admin",
            "active": True,
            "created_at": now,
        },
    ])
    await grant_support_access(db, TEST_TENANT, agent_id, role="support")
    await grant_support_access(db, TEST_TENANT, supervisor_id, role="clinic_admin")

    transport = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport, base_url="https://test") as patient_client,
        AsyncClient(transport=transport, base_url="https://test") as agent_client,
        AsyncClient(transport=transport, base_url="https://test") as supervisor_client,
    ):
        sess_pat = f"sess-pat15-{sfx}"
        sess_agent = f"sess-ag15-{sfx}"
        sess_sup = f"sess-sup15-{sfx}"

        await db["user_sessions"].insert_many([
            {"id": sess_pat, "tenant_id": TEST_TENANT, "user_id": patient_id, "token_hash": token_hash(sess_pat), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
            {"id": sess_agent, "tenant_id": TEST_TENANT, "user_id": agent_id, "token_hash": token_hash(sess_agent), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
            {"id": sess_sup, "tenant_id": TEST_TENANT, "user_id": supervisor_id, "token_hash": token_hash(sess_sup), "created_at": now, "expires_at": now + timedelta(hours=2), "last_seen_at": now},
        ])

        patient_client.cookies.set("teleconsult_session", sess_pat)
        agent_client.cookies.set("teleconsult_session", sess_agent)
        supervisor_client.cookies.set("teleconsult_session", sess_sup)

        # 1. Patient searches knowledge base in English -> fetches seeded published articles
        search_res = await patient_client.get("/api/v1/support-access/knowledge-base/articles?q=video&language=en")
        assert search_res.status_code == 200, search_res.text
        s_data = search_res.json()
        assert s_data["pagination"]["total"] >= 1
        art_id = s_data["items"][0]["id"]

        # 2. Patient requests Hindi translation fallback test -> receives Hindi article or explicit fallback
        hi_res = await patient_client.get("/api/v1/support-access/knowledge-base/articles?q=video&language=hi")
        assert hi_res.status_code == 200
        assert "items" in hi_res.json()

        # 3. Patient views article detail -> increments views count
        art_res = await patient_client.get(f"/api/v1/support-access/knowledge-base/articles/{art_id}")
        assert art_res.status_code == 200
        assert art_res.json()["id"] == art_id

        # 4. Patient submits helpful feedback -> deduplicated per user & version
        fb_res = await patient_client.post(
            f"/api/v1/support-access/knowledge-base/articles/{art_id}/feedback",
            json={"vote": "helpful"},
        )
        assert fb_res.status_code == 200
        assert fb_res.json()["status"] in {"recorded", "unchanged"}

        # 5. Contextual Article Recommendations for Report Issue Modal
        rec_res = await patient_client.post(
            "/api/v1/support-access/knowledge-base/recommendations",
            json={"category": "technical", "source_module": "video_consultation", "language": "en"},
        )
        assert rec_res.status_code == 200
        assert isinstance(rec_res.json(), list)

        # 6. Admin/Supervisor creates new draft article
        create_res = await supervisor_client.post(
            "/api/v1/support-dashboard/knowledge-base/articles",
            json={
                "title": f"New Policy Guide {sfx}",
                "short_description": "Custom admin knowledge base article draft.",
                "content": "Full content for custom policy guide.",
                "category": "billing",
                "language": "en",
                "target_audience": "patient",
            },
        )
        assert create_res.status_code == 201, create_res.text
        new_art_id = create_res.json()["id"]
        assert create_res.json()["status"] == "draft"

        # 7. SECURITY TEST: Ordinary Support Agent attempts publication -> HTTP 403 Forbidden
        unauth_pub = await agent_client.post(f"/api/v1/support-dashboard/knowledge-base/articles/{new_art_id}/publish")
        assert unauth_pub.status_code == 403, unauth_pub.text

        # 8. Authorized Supervisor publishes draft article -> status changes to published
        pub_res = await supervisor_client.post(
            f"/api/v1/support-dashboard/knowledge-base/articles/{new_art_id}/publish",
        )
        assert pub_res.status_code == 200, pub_res.text
        assert pub_res.json()["status"] == "published"

        # 9. Supervisor unpublishes / archives article -> status changes to archived
        unpub_res = await supervisor_client.post(
            f"/api/v1/support-dashboard/knowledge-base/articles/{new_art_id}/unpublish",
        )
        assert unpub_res.status_code == 200, unpub_res.text
        assert unpub_res.json()["status"] == "archived"

        # 10. Supervisor queries Knowledge Base Analytics
        analytics_res = await supervisor_client.get(
            "/api/v1/support-dashboard/knowledge-base/analytics",
        )
        assert analytics_res.status_code == 200
        a_data = analytics_res.json()
        assert a_data["total_articles"] >= 1
        assert a_data["published_articles"] >= 1

        # 11. Create synthetic English, Hindi, and Kannada versions under SAME translation_group_id
        group_id = f"kb-group-multi-{sfx}"
        en_res = await supervisor_client.post(
            "/api/v1/support-dashboard/knowledge-base/articles",
            json={
                "title": "Appointment Rescheduling Policy",
                "short_description": "English guide for appointment rescheduling.",
                "content": "You can reschedule your visit 2 hours before the start time.",
                "category": "appointment",
                "language": "en",
                "translation_group_id": group_id,
            },
        )
        hi_res = await supervisor_client.post(
            "/api/v1/support-dashboard/knowledge-base/articles",
            json={
                "title": "अपॉइंटमेंट पुनर्निर्धारण नीति",
                "short_description": "अपॉइंटमेंट पुनर्निर्धारण के लिए हिंदी निर्देश।",
                "content": "आप शुरू होने के 2 घंटे पहले अपनी यात्रा का समय बदल सकते हैं।",
                "category": "appointment",
                "language": "hi",
                "translation_group_id": group_id,
            },
        )
        kn_res = await supervisor_client.post(
            "/api/v1/support-dashboard/knowledge-base/articles",
            json={
                "title": "ಅಪಾಯಿಂಟ್‌ಮೆಂಟ್ ಮರುಹೊಂದಿಸುವ ನೀತಿ",
                "short_description": "ಅಪಾಯಿಂಟ್‌ಮೆಂಟ್ ಮರುಹೊಂದಿಸಲು ಕನ್ನಡ ಮಾರ್ಗದರ್ಶಿ.",
                "content": "ನಿಮ್ಮ ಭೇಟಿಯ ಸಮಯವನ್ನು 2 ಗಂಟೆಗಳ ಮೊದಲು ಮರುಹೊಂದಿಸಬಹುದು.",
                "category": "appointment",
                "language": "kn",
                "translation_group_id": group_id,
            },
        )
        assert en_res.status_code == 201
        assert hi_res.status_code == 201
        assert kn_res.status_code == 201

        # Publish English & Hindi versions
        await supervisor_client.post(f"/api/v1/support-dashboard/knowledge-base/articles/{en_res.json()['id']}/publish")
        await supervisor_client.post(f"/api/v1/support-dashboard/knowledge-base/articles/{hi_res.json()['id']}/publish")

        # Patient searches in Hindi -> receives Hindi article under same translation_group_id
        hi_search = await patient_client.get("/api/v1/support-access/knowledge-base/articles?q=पुनर्निर्धारण&language=hi")
        assert hi_search.status_code == 200
        assert hi_search.json()["pagination"]["total"] >= 1

        # 12. IMMUTABLE VERSION HISTORY WORKFLOW & REJECTION TEST
        v1_art_id = en_res.json()["id"]

        # Step A: Publish Version 1
        v1_pub = await supervisor_client.post(f"/api/v1/support-dashboard/knowledge-base/articles/{v1_art_id}/publish")
        assert v1_pub.status_code == 200

        # Verify Version 1 saved in immutable revisions collection
        rev_v1 = await db["knowledge_base_article_revisions"].find_one({"tenant_id": TEST_TENANT, "article_id": v1_art_id, "version": 1})
        assert rev_v1 is not None
        assert rev_v1["title"] == "Appointment Rescheduling Policy"

        # Step B: Supervisor rejects a draft with recorded reason
        rej_res = await supervisor_client.post(
            f"/api/v1/support-dashboard/knowledge-base/articles/{kn_res.json()['id']}/reject",
            json={"reason": "Kannada translation requires medical terminology review."},
        )
        assert rej_res.status_code == 200
        assert rej_res.json()["status"] == "rejected"
        assert rej_res.json()["review_reason"] == "Kannada translation requires medical terminology review."
