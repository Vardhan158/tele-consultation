"""Safe, idempotent MongoDB data migration helpers."""
from datetime import UTC, datetime
from typing import Any

from pymongo.errors import DuplicateKeyError


async def migrate_legacy_escalations_to_support_escalations(
    db: Any,
    *,
    tenant_id: str | None = None,
    allow_non_test_db: bool = False,
) -> dict[str, int]:
    """Copy legacy `escalations` documents into `support_escalations` idempotently.

    - Never deletes or mutates legacy documents in `escalations`.
    - Deduplicates by `(tenant_id, original_ticket_id)` and `(tenant_id, id)`.
    - Refuses to execute against non-test databases unless `allow_non_test_db=True`
      is explicitly passed.
    """
    db_name = str(getattr(db, "name", "") or "").lower()
    if db_name and "test" not in db_name and not allow_non_test_db:
        raise RuntimeError(
            f"Refusing to run legacy escalation migration against non-test database '{db_name}'"
        )

    query: dict[str, Any] = {}
    if tenant_id is not None:
        query["tenant_id"] = tenant_id

    legacy_col = db["escalations"]
    target_col = db["support_escalations"]

    scanned = 0
    migrated = 0
    skipped_existing = 0
    skipped_invalid = 0
    now = datetime.now(UTC)

    cursor = legacy_col.find(query)
    if hasattr(cursor, "__aiter__"):
        docs = [doc async for doc in cursor]
    else:
        docs = list(cursor)

    for doc in docs:
        scanned += 1
        doc_tenant = str(doc.get("tenant_id") or "").strip()
        orig_ticket_id = str(doc.get("original_ticket_id") or "").strip()
        esc_id = str(doc.get("id") or "").strip()
        dest_team = str(doc.get("destination_team") or "").strip() or "Engineering"

        if not doc_tenant or not orig_ticket_id or not esc_id:
            skipped_invalid += 1
            continue

        existing = await target_col.find_one({
            "tenant_id": doc_tenant,
            "$or": [
                {"original_ticket_id": orig_ticket_id},
                {"id": esc_id},
            ],
        })
        if existing:
            skipped_existing += 1
            continue

        copy_doc = {k: v for k, v in doc.items() if k != "_id"}
        copy_doc["tenant_id"] = doc_tenant
        copy_doc["original_ticket_id"] = orig_ticket_id
        copy_doc["destination_team"] = dest_team
        copy_doc["migrated_from"] = "escalations"
        copy_doc["migrated_at"] = now

        try:
            await target_col.insert_one(copy_doc)
            migrated += 1
        except DuplicateKeyError:
            skipped_existing += 1

    return {
        "scanned": scanned,
        "migrated": migrated,
        "skipped_existing": skipped_existing,
        "skipped_invalid": skipped_invalid,
        "legacy_preserved": scanned,
    }
