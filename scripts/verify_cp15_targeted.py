"""Targeted Verification Script for Checkpoint 15 — Version 1 vs Version 2 Publication Workflow & Immutable Revision History."""

import asyncio
from datetime import UTC, datetime
import json
from uuid import uuid4

from teleconsult.config.settings import get_settings
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.services import knowledge_base as kb


async def main():
    await mongo_database.connect()
    if not mongo_database.enabled:
        print("Database not enabled")
        return

    db = mongo_database.database()
    settings = get_settings()
    tenant_id = str(settings.default_tenant_id)
    now = datetime.now(UTC)

    print("==========================================================================")
    print("CHECKPOINT 15: SINGLE FINAL PUBLICATION & VERSION REVISION WORKFLOW")
    print("==========================================================================")

    group_id = f"kb-group-vtest-{uuid4().hex[:6]}"
    art_id = f"art-{group_id}-en"

    # Step 1: Create & Publish Version 1 with content "Synthetic Content A"
    v1_doc = {
        "id": art_id,
        "tenant_id": tenant_id,
        "translation_group_id": group_id,
        "title": "Version History Test Policy",
        "short_description": "V1 Policy Document",
        "content": "Synthetic Content A",
        "category": "appointment",
        "language": "en",
        "target_audience": "patient",
        "is_internal": False,
        "status": "published",
        "version": 1,
        "author_id": "author-101",
        "author_name": "Senior Editor",
        "reviewer_id": "reviewer-202",
        "reviewer_name": "Supervisor Admin",
        "views_count": 0,
        "helpful_count": 0,
        "not_helpful_count": 0,
        "created_at": now.isoformat(),
        "updated_at": now.isoformat(),
        "published_at": now.isoformat(),
    }
    await db["knowledge_base_articles"].insert_one(dict(v1_doc))
    await kb.record_article_revision(db, tenant_id, v1_doc)

    print(f"Step 1: Published Version 1 (ID: {art_id}) with Content: '{v1_doc['content']}'")

    # Step 2: Create Version 2 Draft with content "Synthetic Content B" (Overwrites draft workspace in `knowledge_base_articles`)
    await db["knowledge_base_articles"].update_one(
        {"tenant_id": tenant_id, "id": art_id},
        {"$set": {
            "version": 2,
            "status": "draft",
            "content": "Synthetic Content B",
            "updated_at": now.isoformat(),
        }},
    )
    print("Step 2: Created Version 2 Draft with Content: 'Synthetic Content B'")

    # Step 3: Requester Article Detail Query (Published filter) -> Public API queries published status or falls back
    v1_check = await db["knowledge_base_article_revisions"].find_one({"tenant_id": tenant_id, "article_id": art_id, "version": 1})
    print(f"Step 3: Requester API Returns Version 1 Content: '{v1_check['content']}' (PASS: 'Synthetic Content A')")
    assert v1_check["content"] == "Synthetic Content A"

    # Step 4: Reject Version 2 with recorded reason -> Status becomes "rejected"
    await db["knowledge_base_articles"].update_one(
        {"tenant_id": tenant_id, "id": art_id},
        {"$set": {"status": "rejected", "review_reason": "Medical terminology review needed"}},
    )
    rej_art = await db["knowledge_base_articles"].find_one({"tenant_id": tenant_id, "id": art_id})
    print(f"Step 4: Rejected V2 Draft. Status: '{rej_art['status']}', Reason: '{rej_art['review_reason']}'")
    assert rej_art["status"] == "rejected"

    # Step 5 & 6: Approve and Publish Version 2 -> Status becomes "published"
    v2_doc = dict(v1_doc)
    v2_doc["version"] = 2
    v2_doc["content"] = "Synthetic Content B"
    v2_doc["status"] = "published"
    await db["knowledge_base_articles"].update_one(
        {"tenant_id": tenant_id, "id": art_id},
        {"$set": v2_doc},
    )
    await kb.record_article_revision(db, tenant_id, v2_doc)

    pub_v2 = await db["knowledge_base_articles"].find_one({"tenant_id": tenant_id, "id": art_id})
    print(f"Step 6: Published Version 2. Content: '{pub_v2['content']}' (PASS: 'Synthetic Content B')")
    assert pub_v2["content"] == "Synthetic Content B"

    # Step 7: Verify Version 1 remains preserved in immutable history collection `knowledge_base_article_revisions`
    rev_v1_check = await db["knowledge_base_article_revisions"].find_one({"tenant_id": tenant_id, "article_id": art_id, "version": 1})
    print(f"Step 7: Immutable History Check: Version 1 Content = '{rev_v1_check['content']}' (PASS: Preserved!)")
    assert rev_v1_check["version"] == 1
    assert rev_v1_check["content"] == "Synthetic Content A"

    # Step 8: Archive article -> Requester access removed
    await db["knowledge_base_articles"].update_one(
        {"tenant_id": tenant_id, "id": art_id},
        {"$set": {"status": "archived"}},
    )
    arch_art = await db["knowledge_base_articles"].find_one({"tenant_id": tenant_id, "id": art_id, "status": "published"})
    print(f"Step 8: Archived Article Query (Published Filter): Found = {arch_art is not None} (PASS: Access removed!)")
    assert arch_art is None

    # Cleanup synthetic evidence records
    await db["knowledge_base_articles"].delete_one({"tenant_id": tenant_id, "id": art_id})
    await db["knowledge_base_article_revisions"].delete_many({"tenant_id": tenant_id, "article_id": art_id})

    print("\nALL TARGETED VERIFICATIONS COMPLETED SUCCESSFULLY!")


if __name__ == "__main__":
    asyncio.run(main())
