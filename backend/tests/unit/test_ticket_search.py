"""Unit tests for Checkpoint 11 — Enterprise Ticket Search, Advanced Filters, Pagination, & Idempotency Engine."""

import re

import pytest
from fastapi import HTTPException

from teleconsult.services import ticket_search


class MockCollection:
    def __init__(self, name: str, docs: list[dict] | None = None):
        self.name = name
        self.docs = docs or []

    async def find_one(self, query: dict, projection=None, session=None):
        for doc in self.docs:
            if self._matches(doc, query):
                return dict(doc)
        return None

    def find(self, query: dict, projection=None):
        matched = [dict(d) for d in self.docs if self._matches(d, query)]

        class Cursor:
            def __init__(self, items):
                self.items = items
                self._skip = 0
                self._limit = None

            def sort(self, key_or_list, direction=1):
                if isinstance(key_or_list, str):
                    self.items.sort(key=lambda x: x.get(key_or_list, 99), reverse=(direction == -1))
                elif isinstance(key_or_list, list):
                    for field, dir_val in reversed(key_or_list):
                        self.items.sort(key=lambda x: x.get(field, 99), reverse=(dir_val == -1))
                return self

            def skip(self, n):
                self._skip = n
                return self

            def limit(self, n):
                self._limit = n
                return self

            async def to_list(self, length=1000):
                res = self.items[self._skip:]
                if self._limit is not None:
                    res = res[:self._limit]
                return res

            def __aiter__(self):
                self._idx = 0
                return self

            async def __anext__(self):
                res = await self.to_list(1000)
                if self._idx < len(res):
                    item = res[self._idx]
                    self._idx += 1
                    return item
                raise StopAsyncIteration

        return Cursor(matched)

    async def count_documents(self, query: dict) -> int:
        return len([d for d in self.docs if self._matches(d, query)])

    async def insert_one(self, doc: dict, session=None):
        if any(d.get("idempotency_key") == doc.get("idempotency_key") and doc.get("idempotency_key") is not None for d in self.docs):
            from pymongo.errors import DuplicateKeyError
            raise DuplicateKeyError("Duplicate key error on idempotency_key")
        self.docs.append(dict(doc))

        class Res:
            acknowledged = True

        return Res()

    def _matches(self, doc: dict, query: dict) -> bool:
        if "$and" in query:
            return all(self._matches(doc, q) for q in query["$and"])
        if "$or" in query:
            return any(self._matches(doc, q) for q in query["$or"])
        for k, v in query.items():
            if k in ("$or", "$and"):
                continue
            if isinstance(v, dict):
                if "$in" in v:
                    if doc.get(k) not in v["$in"]:
                        return False
                if "$nin" in v:
                    if doc.get(k) in v["$nin"]:
                        return False
                if "$regex" in v:
                    pattern = v["$regex"]
                    flags = re.IGNORECASE if v.get("$options") == "i" else 0
                    val = str(doc.get(k) or "")
                    if not re.search(pattern, val, flags):
                        return False
                if "$exists" in v:
                    exists = k in doc and doc.get(k) is not None
                    if v["$exists"] != exists:
                        return False
            elif doc.get(k) != v:
                return False
        return True


class MockDB(dict):
    def __init__(self):
        super().__init__()
        self["support_tickets"] = MockCollection("support_tickets")
        self["support_ticket_events"] = MockCollection("support_ticket_events")
        self["support_escalations"] = MockCollection("support_escalations")
        self["support_departments"] = MockCollection("support_departments")
        self["sla_config"] = MockCollection("sla_config")


def test_build_ticket_search_query_regex_escaping_and_filters():
    q_str = "user+test(123)@example.com"
    query = ticket_search.build_ticket_search_query(
        tenant_id="tenant-01",
        q=q_str,
        status="open",
        priority="high",
        category="billing",
        department_id="dept-1",
        unassigned_only=True,
    )

    assert "$and" in query
    and_list = query["$and"]
    assert {"tenant_id": "tenant-01"} in and_list
    assert {"status": "open"} in and_list
    assert {"priority": "high"} in and_list
    assert {"category": "billing"} in and_list
    assert {"department_id": "dept-1"} in and_list

    escaped = ticket_search._escape_regex_query(q_str)
    search_clause = [c for c in and_list if "$or" in c and any("subject" in item for item in c["$or"])][0]
    subject_cond = [item for item in search_clause["$or"] if "subject" in item][0]
    assert subject_cond["subject"]["$regex"] == escaped


def test_payload_hash_fingerprinting():
    p1 = {"category": "billing", "subject": "Refund Request", "description": "Need refund for failed consultation", "priority": "high"}
    p2 = {"category": "billing", "subject": "Refund Request", "description": "Need refund for failed consultation", "priority": "high"}
    p3 = {"category": "billing", "subject": "Different Subject", "description": "Need refund", "priority": "high"}

    h1 = ticket_search.compute_payload_hash(p1)
    h2 = ticket_search.compute_payload_hash(p2)
    h3 = ticket_search.compute_payload_hash(p3)

    assert h1 == h2
    assert h1 != h3


@pytest.mark.asyncio
async def test_idempotent_ticket_creation_and_conflict_detection():
    db = MockDB()
    tenant_id = "tenant-01"
    req_id = "user-100"
    raw_key = "idem-key-abc-123"

    scoped_key = ticket_search.scope_idempotency_key(tenant_id, req_id, raw_key)
    assert scoped_key == "tenant-01:user-100:idem-key-abc-123"

    payload1 = {"category": "technical", "subject": "Video error", "description": "Call dropped after 2 mins", "priority": "medium"}
    hash1 = ticket_search.compute_payload_hash(payload1)

    assert await ticket_search.check_idempotent_ticket(db, tenant_id, scoped_key, hash1) is None

    ticket_doc = {
        "id": "SUP-1001",
        "tenant_id": tenant_id,
        "requester_id": req_id,
        "idempotency_key": scoped_key,
        "payload_hash": hash1,
        "subject": "Video error",
    }
    await db["support_tickets"].insert_one(ticket_doc)

    replayed = await ticket_search.check_idempotent_ticket(db, tenant_id, scoped_key, hash1)
    assert replayed is not None
    assert replayed["id"] == "SUP-1001"

    payload_diff = {"category": "technical", "subject": "Different issue entirely", "description": "Something else", "priority": "urgent"}
    hash_diff = ticket_search.compute_payload_hash(payload_diff)

    with pytest.raises(HTTPException) as exc_info:
        await ticket_search.check_idempotent_ticket(db, tenant_id, scoped_key, hash_diff)
    assert exc_info.value.status_code == 409


@pytest.mark.asyncio
async def test_find_related_unresolved_tickets_scopes_to_requester():
    db = MockDB()
    tenant_id = "tenant-01"
    req_user1 = "patient-001"
    req_user2 = "patient-002"

    await db["support_tickets"].insert_one({
        "id": "SUP-REL-01",
        "tenant_id": tenant_id,
        "requester_id": req_user1,
        "category": "video_connection",
        "status": "in_progress",
        "subject": "Video lag on session",
        "appointment_id": "apt-99",
        "created_at": "2026-12-14T09:00:00Z",
    })

    await db["support_tickets"].insert_one({
        "id": "SUP-REL-02",
        "tenant_id": tenant_id,
        "requester_id": req_user2,
        "category": "video_connection",
        "status": "open",
        "subject": "Private ticket user2",
        "appointment_id": "apt-99",
        "created_at": "2026-12-14T09:05:00Z",
    })

    related1 = await ticket_search.find_related_unresolved_tickets(db, tenant_id, req_user1, category="video_connection", appointment_id="apt-99")
    assert len(related1) == 1
    assert related1[0]["id"] == "SUP-REL-01"

    related2 = await ticket_search.find_related_unresolved_tickets(db, tenant_id, req_user2, category="video_connection", appointment_id="apt-99")
    assert len(related2) == 1
    assert related2[0]["id"] == "SUP-REL-02"


@pytest.mark.asyncio
async def test_paginated_execute_ticket_search_with_tie_breaker_sorting():
    db = MockDB()
    tenant_id = "tenant-01"

    for i in range(1, 6):
        await db["support_tickets"].insert_one({
            "id": f"SUP-PAG-{i:02d}",
            "tenant_id": tenant_id,
            "status": "open",
            "priority": "medium",
            "subject": f"Paginated Ticket {i}",
            "created_at": f"2026-12-14T10:0{i}:00Z",
        })

    base_query = ticket_search.build_ticket_search_query(tenant_id, status="open")

    res_p1 = await ticket_search.execute_ticket_search(db, tenant_id, base_query, page=1, page_size=2, sort_by="created_at", sort_order="desc")
    assert res_p1["pagination"]["total"] == 5
    assert res_p1["pagination"]["page"] == 1
    assert res_p1["pagination"]["total_pages"] == 3
    assert len(res_p1["items"]) == 2
    assert res_p1["items"][0]["id"] == "SUP-PAG-05"
    assert res_p1["items"][1]["id"] == "SUP-PAG-04"

    res_p2 = await ticket_search.execute_ticket_search(db, tenant_id, base_query, page=2, page_size=2, sort_by="created_at", sort_order="desc")
    assert len(res_p2["items"]) == 2
    assert res_p2["items"][0]["id"] == "SUP-PAG-03"
    assert res_p2["items"][1]["id"] == "SUP-PAG-02"


@pytest.mark.asyncio
async def test_priority_severity_ordering():
    db = MockDB()
    tenant_id = "tenant-01"

    # Insert tickets with different priorities
    prios = ["low", "urgent", "medium", "high"]
    for i, p in enumerate(prios):
        prio_wt = 1 if p == "urgent" else 2 if p == "high" else 3 if p == "medium" else 4
        await db["support_tickets"].insert_one({
            "id": f"SUP-PRIO-{i}",
            "tenant_id": tenant_id,
            "status": "open",
            "priority": p,
            "priority_weight": prio_wt,
            "created_at": f"2026-12-14T10:0{i}:00Z",
        })

    base_query = ticket_search.build_ticket_search_query(tenant_id)
    # sort_order="desc" (most urgent severity first: urgent -> high -> medium -> low)
    res = await ticket_search.execute_ticket_search(db, tenant_id, base_query, page=1, page_size=10, sort_by="priority", sort_order="desc")

    ordered_prios = [item["priority"] for item in res["items"]]
    assert ordered_prios == ["urgent", "high", "medium", "low"]
