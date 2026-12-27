"""Centralized, Dynamic, Multilingual Knowledge Base Service (Checkpoint 15).

Features:
- Dynamic article creation, editing, versioning, and publishing workflow (Draft -> Under Review -> Published -> Archived).
- Multilingual translation group management (en, hi, kn) with explicit language fallback labeling.
- Role-based article visibility & internal support troubleshooting guide protection (PRD Section 15.7).
- Backend-driven search, filtering, and contextual recommendations for Report Issue integration.
- Deduplicated article feedback (helpful / not helpful) and real persisted analytics.
- Safe, idempotent migration of static FAQs.
"""

from __future__ import annotations

import asyncio
import math
import re
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from pymongo import DESCENDING

from teleconsult.services import support_rbac as rbac

_SEEDED_KB_CACHE: set[tuple[int, str]] = set()

SUPPORTED_LANGUAGES = frozenset({"en", "hi", "kn"})
ARTICLE_STATUSES = frozenset({"draft", "under_review", "published", "archived", "rejected"})
TARGET_AUDIENCES = frozenset({"patient", "doctor", "clinic_admin", "support_agent", "support_supervisor", "all"})

DEFAULT_STATIC_FAQS = [
    {
        "translation_group_id": "kb-group-video-01",
        "title": "How do I join my video appointment?",
        "short_description": "Instructions for joining a video consultation and testing media devices.",
        "content": "Open My appointments and select your visit. The waiting room opens 15 minutes before your scheduled time. Allow camera and microphone access, test your setup, then check in.",
        "category": "technical",
        "tags": ["video", "appointments", "joining", "webrtc"],
        "language": "en",
        "target_audience": "patient",
        "is_internal": False,
    },
    {
        "translation_group_id": "kb-group-video-01-hi",
        "title": "अपनी वीडियो अपॉइंटमेंट से कैसे जुड़ें?",
        "short_description": "वीडियो परामर्श में शामिल होने और मीडिया उपकरणों का परीक्षण करने के निर्देश।",
        "content": "मेरी अपॉइंटमेंट खोलें और अपनी यात्रा चुनें। प्रतीक्षालय आपके निर्धारित समय से 15 मिनट पहले खुलता है। कैमरा और माइक्रोफ़ोन एक्सेस की अनुमति दें।",
        "category": "technical",
        "tags": ["video", "hindi"],
        "language": "hi",
        "target_audience": "patient",
        "is_internal": False,
    },
    {
        "translation_group_id": "kb-group-appointments-01",
        "title": "Can I reschedule my appointment?",
        "short_description": "Guide to rescheduling an upcoming appointment in the doctor's clinic timezone.",
        "content": "Yes. Go to My appointments, select your upcoming visit, and choose 'Reschedule'. You can pick a new available slot in your doctor's clinic timezone (IST).",
        "category": "appointment",
        "tags": ["reschedule", "appointments", "booking"],
        "language": "en",
        "target_audience": "patient",
        "is_internal": False,
    },
    {
        "translation_group_id": "kb-group-[#25836F]funds-01",
        "title": "When will I receive my refund?",
        "short_description": "Timeline and processing information for consultation fee refunds.",
        "content": "Refunds for cancelled appointments are initiated immediately and typically post to your original payment method within 5–10 business days.",
        "category": "billing",
        "tags": ["refunds", "payments", "billing"],
        "language": "en",
        "target_audience": "patient",
        "is_internal": False,
    },
    {
        "translation_group_id": "kb-group-doc-video-01",
        "title": "Troubleshooting WebRTC patient connection failures",
        "short_description": "Internal clinician guide for signaling reconnects and diagnostic tickets.",
        "content": "Verify consultation status in Appointments, retry signaling via Reconnect, and inspect RTT/packet loss metrics in Video Diagnostics. Submit an urgent Technical ticket if media fails.",
        "category": "technical",
        "tags": ["webrtc", "doctor", "diagnostics"],
        "language": "en",
        "target_audience": "doctor",
        "is_internal": False,
    },
    {
        "translation_group_id": "kb-group-doc-payouts-01",
        "title": "Inspecting Section 194J TDS deductions and payout ledgers",
        "short_description": "Guide to understanding doctor earnings breakdowns and statutory TDS withholding.",
        "content": "Open Doctor Settings to view your Payout Ledger breakdown. TDS is deducted at 10% under Section 194J (or 20% under Section 206AA if PAN is unverified) once the aggregate FY threshold is crossed.",
        "category": "billing",
        "tags": ["tds", "payouts", "earnings", "tax"],
        "language": "en",
        "target_audience": "doctor",
        "is_internal": False,
    },
    {
        "translation_group_id": "kb-group-[#123D35]ernal-troubleshoot-01",
        "title": "Support Staff Guide: Resolving Stalled WebRTC Video Rooms",
        "short_description": "Internal support troubleshooting playbook for video room disconnects.",
        "content": "1. Inspect Video Diagnostics for candidate pair type and RTT. 2. Verify signaling socket status. 3. If room is stuck in 'connecting' > 5 minutes, use Force End Stalled Session.",
        "category": "technical",
        "tags": ["internal", "support", "playbook", "webrtc"],
        "language": "en",
        "target_audience": "support_agent",
        "is_internal": True,
    },
]


async def seed_default_knowledge_base_articles(db: Any, tenant_id: str) -> None:
    """Idempotently seed standard FAQs into MongoDB knowledge_base_articles collection."""
    cache_key = (id(db), str(tenant_id))
    if cache_key in _SEEDED_KB_CACHE:
        return
    default_ids = [f"art-{t['translation_group_id']}-{t['language']}" for t in DEFAULT_STATIC_FAQS]
    existing_count = await db["knowledge_base_articles"].count_documents(
        {"tenant_id": tenant_id, "id": {"$in": default_ids}}
    )
    if existing_count >= len(default_ids):
        _SEEDED_KB_CACHE.add(cache_key)
        return

    now = datetime.now(UTC)
    for template in DEFAULT_STATIC_FAQS:
        art_id = f"art-{template['translation_group_id']}-{template['language']}"
        dept = await rbac.resolve_ticket_department(db, tenant_id, template["category"])

        await db["knowledge_base_articles"].update_one(
            {"tenant_id": tenant_id, "id": art_id},
            {"$setOnInsert": {
                "id": art_id,
                "tenant_id": tenant_id,
                "translation_group_id": template["translation_group_id"],
                "title": template["title"],
                "short_description": template["short_description"],
                "content": template["content"],
                "category": template["category"],
                "department_id": (dept or {}).get("id"),
                "tags": list(template["tags"]),
                "language": template["language"],
                "target_audience": template["target_audience"],
                "is_internal": template["is_internal"],
                "status": "published",
                "version": 1,
                "author_id": "system",
                "author_name": "Kaizen Care Editorial",
                "reviewer_id": "system",
                "reviewer_name": "Support Operations Lead",
                "views_count": 0,
                "helpful_count": 0,
                "not_helpful_count": 0,
                "created_at": now.isoformat(),
                "updated_at": now.isoformat(),
                "published_at": now.isoformat(),
            }},
            upsert=True,
        )
    _SEEDED_KB_CACHE.add(cache_key)


def _escape_regex(term: str) -> str:
    return re.sub(r"([\.\^\$\*\+\?\(\)\[\]\{\}\\\|\-])", r"\\\1", term)


async def search_knowledge_base_articles(
    db: Any,
    tenant_id: str,
    q: str = "",
    category: str = "",
    language: str = "en",
    target_audience: str = "all",
    is_staff: bool = False,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    """Backend-driven knowledge base search with dynamic language fallback and role-based filters."""
    await seed_default_knowledge_base_articles(db, tenant_id)

    valid_page = max(1, page)
    valid_size = min(100, max(1, page_size))
    skip = (valid_page - 1) * valid_size

    # Base query: published articles for tenant
    base_conds: list[dict[str, Any]] = [
        {"tenant_id": tenant_id},
        {"status": "published"},
    ]

    # Non-staff users MUST NOT see internal support guides
    if not is_staff:
        base_conds.append({"is_internal": False})

    if category and category.strip():
        base_conds.append({"category": category.strip().lower()})

    if target_audience and target_audience != "all":
        base_conds.append({"target_audience": {"$in": [target_audience, "all"]}})

    clean_q = q.strip()[:100] if q else ""
    if clean_q:
        safe_reg = {"$regex": _escape_regex(clean_q), "$options": "i"}
        base_conds.append({
            "$or": [
                {"title": safe_reg},
                {"short_description": safe_reg},
                {"content": safe_reg},
                {"tags": safe_reg},
            ]
        })

    full_query = {"$and": base_conds}

    # Record search query for analytics
    if clean_q:
        await db["knowledge_base_search_analytics"].insert_one({
            "id": str(uuid4()),
            "tenant_id": tenant_id,
            "query": clean_q.lower(),
            "language": language,
            "created_at": datetime.now(UTC).isoformat(),
        })

    # Fetch matching items in requested language
    lang_query = {**full_query, "language": language}
    items, total = await asyncio.gather(
        db["knowledge_base_articles"].find(lang_query).sort("views_count", DESCENDING).skip(skip).limit(valid_size).to_list(valid_size),
        db["knowledge_base_articles"].count_documents(lang_query),
    )

    # Dynamic Language Fallback to English if requested language returns no results
    fallback_used = False
    fallback_notice = None
    if total == 0 and language != "en":
        en_query = {**full_query, "language": "en"}
        items, total = await asyncio.gather(
            db["knowledge_base_articles"].find(en_query).sort("views_count", DESCENDING).skip(skip).limit(valid_size).to_list(valid_size),
            db["knowledge_base_articles"].count_documents(en_query),
        )
        if total > 0:
            fallback_used = True
            fallback_notice = f"Articles are currently unavailable in '{language}'. Displaying primary English version."

    cleaned_items: list[dict[str, Any]] = []
    for item in items:
        item.pop("_id", None)
        total_votes = (item.get("helpful_count") or 0) + (item.get("not_helpful_count") or 0)
        helpful_pct = round((item.get("helpful_count") or 0) / total_votes * 100, 1) if total_votes > 0 else None
        item["helpfulness_pct"] = helpful_pct
        item["fallback_used"] = fallback_used
        cleaned_items.append(item)

    total_pages = math.ceil(total / valid_size) if total > 0 else 1

    return {
        "items": cleaned_items,
        "pagination": {
            "total": total,
            "page": valid_page,
            "page_size": valid_size,
            "total_pages": total_pages,
            "has_next": valid_page < total_pages,
            "has_prev": valid_page > 1,
        },
        "language": language,
        "fallback_used": fallback_used,
        "fallback_notice": fallback_notice,
    }


async def recommend_contextual_articles(
    db: Any,
    tenant_id: str,
    category: str,
    source_module: str = "",
    language: str = "en",
    is_staff: bool = False,
    limit: int = 3,
) -> list[dict[str, Any]]:
    """Suggest relevant published articles when a user prepares to report an issue (PRD Section 15.9)."""
    norm_cat = category.strip().lower() if category else "general"
    conds: list[dict[str, Any]] = [
        {"tenant_id": tenant_id},
        {"status": "published"},
        {"category": norm_cat},
    ]
    if not is_staff:
        conds.append({"is_internal": False})

    cursor = db["knowledge_base_articles"].find({"$and": conds}).sort("helpful_count", DESCENDING).limit(limit)
    items = [dict(x) async for x in cursor]
    if not items and norm_cat != "general":
        # Fallback to general category
        gen_conds = [{"tenant_id": tenant_id}, {"status": "published"}, {"category": "general"}]
        if not is_staff:
            gen_conds.append({"is_internal": False})
        items = [dict(x) async for x in db["knowledge_base_articles"].find({"$and": gen_conds}).limit(limit)]

    cleaned: list[dict[str, Any]] = []
    for item in items:
        item.pop("_id", None)
        cleaned.append(item)
    return cleaned


async def record_article_feedback(
    db: Any,
    tenant_id: str,
    article_id: str,
    user_id: str,
    vote: str,  # "helpful" | "not_helpful"
) -> dict[str, Any]:
    """Deduplicate article feedback per user & version, and update article helpfulness counters."""
    if vote not in {"helpful", "not_helpful"}:
        raise HTTPException(422, "Vote must be 'helpful' or 'not_helpful'")

    article = await db["knowledge_base_articles"].find_one({"tenant_id": tenant_id, "id": article_id})
    if not article:
        raise HTTPException(404, "Knowledge base article not found")

    art_version = int(article.get("version", 1))
    feedback_id = f"fb-{article_id}-{user_id}-v{art_version}"

    existing = await db["knowledge_base_feedback"].find_one({"tenant_id": tenant_id, "id": feedback_id})
    now = datetime.now(UTC).isoformat()

    if existing:
        prev_vote = existing.get("vote")
        if prev_vote == vote:
            return {"status": "unchanged", "helpful_count": article.get("helpful_count", 0), "not_helpful_count": article.get("not_helpful_count", 0)}

        # Update vote
        await db["knowledge_base_feedback"].update_one(
            {"tenant_id": tenant_id, "id": feedback_id},
            {"$set": {"vote": vote, "updated_at": now}},
        )
        if vote == "helpful":
            inc_spec = {"helpful_count": 1, "not_helpful_count": -1}
        else:
            inc_spec = {"helpful_count": -1, "not_helpful_count": 1}

        await db["knowledge_base_articles"].update_one(
            {"tenant_id": tenant_id, "id": article_id},
            {"$inc": inc_spec},
        )
    else:
        # First time vote
        await db["knowledge_base_feedback"].insert_one({
            "id": feedback_id,
            "tenant_id": tenant_id,
            "article_id": article_id,
            "article_version": art_version,
            "user_id": user_id,
            "vote": vote,
            "created_at": now,
        })
        inc_key = "helpful_count" if vote == "helpful" else "not_helpful_count"
        await db["knowledge_base_articles"].update_one(
            {"tenant_id": tenant_id, "id": article_id},
            {"$inc": {inc_key: 1}},
        )

    updated_art = await db["knowledge_base_articles"].find_one({"tenant_id": tenant_id, "id": article_id})
    return {
        "status": "recorded",
        "helpful_count": updated_art.get("helpful_count", 0),
        "not_helpful_count": updated_art.get("not_helpful_count", 0),
    }


async def record_article_revision(db: Any, tenant_id: str, article: dict[str, Any]) -> None:
    """Store an immutable historical snapshot of an article version in knowledge_base_article_revisions."""
    art_id = str(article["id"])
    version = int(article.get("version", 1))
    rev_id = f"rev-{art_id}-v{version}"

    rev_doc = {
        "id": rev_id,
        "tenant_id": tenant_id,
        "article_id": art_id,
        "version": version,
        "translation_group_id": article.get("translation_group_id"),
        "title": sanitize_html_content(article.get("title")),
        "short_description": sanitize_html_content(article.get("short_description")),
        "content": sanitize_html_content(article.get("content")),
        "category": article.get("category"),
        "language": article.get("language"),
        "status": article.get("status"),
        "author_id": article.get("author_id"),
        "author_name": article.get("author_name"),
        "reviewer_id": article.get("reviewer_id"),
        "reviewer_name": article.get("reviewer_name"),
        "published_at": article.get("published_at"),
        "archived_at": article.get("archived_at"),
        "created_at": article.get("created_at") or datetime.now(UTC).isoformat(),
    }
    await db["knowledge_base_article_revisions"].update_one(
        {"tenant_id": tenant_id, "id": rev_id},
        {"$set": rev_doc},
        upsert=True,
    )


def sanitize_html_content(text: str | None) -> str:
    """Sanitize article titles, descriptions, and content against stored XSS attacks."""
    if not text:
        return ""
    cleaned = re.sub(r"(?i)<script\b[^<]*(?:(?!<\/script>)<[^<]*)*<\/script>", "", text)
    cleaned = re.sub(r"(?i)javascript\s*:", "", cleaned)
    cleaned = re.sub(r"(?i)\bon\w+\s*=", "", cleaned)
    return cleaned.strip()
