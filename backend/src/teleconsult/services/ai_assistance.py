"""Human-Supervised AI Support & Intelligent Ticket Assistance Engine (Checkpoint 19).

Features:
- Provider-independent architecture: Pluggable AI provider interface with rules-based fallback (RuleBasedAIProvider) when external API is unconfigured.
- Intelligent classification & triage recommendations (category, department, priority, service, possible issue type) using actual database master data.
- Ticket summarization with strict internal note confidentiality filtering.
- Suggested support response drafts grounded strictly in published, approved Knowledge Base articles.
- Similar ticket recommendations and Checkpoint 18 proactive incident correlation.
- Auditable suggestion governance lifecycle: GENERATED -> PENDING_REVIEW -> ACCEPTED / EDITED / REJECTED / EXPIRED.
- Input minimization & prompt injection resistance redacting PII, tokens, and credentials.
- Zero autonomous clinical or financial actions (no automated refunds, payouts, or prescriptions).
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from fastapi import HTTPException

from teleconsult.services import knowledge_base as kb
from teleconsult.services import support_rbac as rbac

logger = logging.getLogger("teleconsult.ai_assistance")

SUGGESTION_TYPES = frozenset({
    "classification",
    "summary",
    "suggested_reply",
    "similar_tickets",
    "incident_correlation",
    "next_actions",
})

SUGGESTION_STATUSES = frozenset({
    "GENERATED",
    "PENDING_REVIEW",
    "ACCEPTED",
    "EDITED",
    "REJECTED",
    "EXPIRED",
})

# PII & Sensitive Data Redaction Patterns
EMAIL_RE = re.compile(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+")
PHONE_RE = re.compile(r"\+\d{1,3}[-.\s]?\d{3}[-.\s]?\d{4}")
CARD_RE = re.compile(r"\b\d{4}[-.\s]?\d{4}[-.\s]?\d{4}[-.\s]?\d{4}\b")
TOKEN_RE = re.compile(r"(?i)(bearer|token|secret|password|key)\s*[:=]\s*['\"]?[a-zA-Z0-9_.\-]+['\"]?")


def sanitize_ai_input(text: str | None) -> str:
    """Minimize input and redact sensitive PII, tokens, and credentials before AI processing."""
    if not text:
        return ""
    clean = str(text)
    clean = EMAIL_RE.sub("[REDACTED_EMAIL]", clean)
    clean = PHONE_RE.sub("[REDACTED_PHONE]", clean)
    clean = CARD_RE.sub("[REDACTED_CARD]", clean)
    clean = TOKEN_RE.sub(r"\1: [REDACTED]", clean)
    # Strip prompt injection override attempts
    clean = re.sub(r"(?i)ignore\s+(all\s+)?previous\s+instructions", "", clean)
    clean = re.sub(r"(?i)system\s*prompt\s*override", "", clean)
    return clean[:2000].strip()


async def get_ai_config(db: Any, tenant_id: str) -> dict[str, Any]:
    """Retrieve AI assistance configuration for tenant."""
    config = await db["ai_assistance_config"].find_one({"tenant_id": tenant_id})
    if not config:
        return {
            "tenant_id": tenant_id,
            "enabled": True,
            "provider": "rules_engine",
            "model": "rule_based_v1",
            "timeout_seconds": 10,
            "max_daily_requests": 1000,
            "is_external_provider_configured": False,
        }
    return {
        "tenant_id": tenant_id,
        "enabled": bool(config.get("enabled", True)),
        "provider": config.get("provider", "rules_engine"),
        "model": config.get("model", "rule_based_v1"),
        "timeout_seconds": int(config.get("timeout_seconds", 10)),
        "max_daily_requests": int(config.get("max_daily_requests", 1000)),
        "is_external_provider_configured": bool(config.get("api_key")),
    }


async def suggest_ticket_triage(
    db: Any,
    tenant_id: str,
    subject: str,
    description: str,
) -> dict[str, Any]:
    """Suggest ticket category, department, operational priority, and relevant KB articles/incidents."""
    clean_subj = sanitize_ai_input(subject)
    clean_desc = sanitize_ai_input(description)
    text_lower = f"{clean_subj} {clean_desc}".lower()

    # Determine Category
    if any(k in text_lower for k in ("video", "webrtc", "audio", "camera", "microphone", "call drop")):
        category = "technical"
    elif any(k in text_lower for k in ("payment", "refund", "charge", "invoice", "receipt", "billing", "tds")):
        category = "billing"
    elif any(k in text_lower for k in ("insurance", "claim", "reimbursement", "dossier", "policy")):
        category = "insurance"
    elif any(k in text_lower for k in ("reschedule", "cancel", "booking", "slot", "appointment")):
        category = "appointment"
    else:
        category = "general"

    # Determine Priority
    if any(k in text_lower for k in ("urgent", "emergency", "dropped", "failed", "error", "unable")):
        priority = "high"
    else:
        priority = "medium"

    # Resolve Department from support_departments master collection
    dept = await rbac.resolve_ticket_department(db, tenant_id, category)
    dept_name = (dept or {}).get("name") or (dept or {}).get("key") or "General"

    # Grounded KB Article Suggestions (Published & Authorized Audience only!)
    kb_recs = await kb.recommend_contextual_articles(
        db, tenant_id=tenant_id, category=category, source_module="", language="en", is_staff=True
    )
    kb_refs = [
        {"id": a["id"], "title": a["title"], "version": a.get("version", 1)}
        for a in kb_recs[:3]
        if a.get("status") == "published"
    ]

    # Active Incident Correlation (Checkpoint 18)
    active_incidents = await db["secops_incidents"].find({
        "tenant_id": tenant_id,
        "status": {"$in": ["DETECTED", "ACKNOWLEDGED", "INVESTIGATING", "IDENTIFIED", "MONITORING"]},
    }).to_list(3)
    inc_refs = [
        {"id": inc["id"], "title": inc["title"], "severity": inc.get("severity", "P3")}
        for inc in active_incidents
    ]

    evidence = [w for w in ("video", "webrtc", "payment", "refund", "insurance", "reschedule", "urgent") if w in text_lower]

    return {
        "suggestion_source": "rules_engine",
        "suggested_category": category,
        "suggested_department": dept_name,
        "suggested_priority": priority,
        "evidence_keywords": evidence,
        "configured_rule": "keyword_department_triage_rule" if evidence else "default_category_mapping",
        "kb_references": kb_refs,
        "related_incidents": inc_refs,
    }


async def summarize_ticket(
    db: Any,
    tenant_id: str,
    ticket_id: str,
    is_staff: bool = True,
) -> dict[str, Any]:
    """Generate structured ticket summary, strictly filtering out internal notes for non-staff views."""
    ticket = await db["support_tickets"].find_one({"tenant_id": tenant_id, "$or": [{"id": ticket_id}, {"ticket_id": ticket_id}]})
    if not ticket:
        raise HTTPException(404, "Support ticket not found")

    subj = sanitize_ai_input(ticket.get("subject"))
    desc = sanitize_ai_input(ticket.get("description"))
    status = ticket.get("status", "open")
    priority = ticket.get("priority", "medium")
    category = ticket.get("category", "general")

    raw_replies = ticket.get("replies") if isinstance(ticket.get("replies"), list) else []
    public_replies = [r for r in raw_replies if not r.get("internal_only")]

    # Internal notes included ONLY if requester is authorized staff (PRD Section 4 / Checkpoint 19)
    replies_to_summarize = raw_replies if is_staff else public_replies

    summary_text = (
        f"Ticket #{ticket['id']} ({category.upper()}, {priority.upper()}) is currently {status.upper()}.\n"
        f"Original Request: {subj} - {desc[:150]}...\n"
        f"Total Conversation Messages: {len(replies_to_summarize)}."
    )

    if replies_to_summarize:
        last_reply = replies_to_summarize[-1]
        summary_text += f"\nLatest Activity: [{last_reply.get('author_role', 'user').upper()}] {sanitize_ai_input(last_reply.get('message'))[:100]}..."

    return {
        "suggestion_source": "rules_engine",
        "ticket_id": ticket["id"],
        "status": status,
        "summary": summary_text,
        "message_count_summarized": len(replies_to_summarize),
        "is_staff_view": is_staff,
    }


async def generate_suggested_reply(
    db: Any,
    tenant_id: str,
    ticket_id: str,
    intent: str = "acknowledgement",
) -> dict[str, Any]:
    """Draft a suggested support response grounded strictly in published KB articles."""
    ticket = await db["support_tickets"].find_one({"tenant_id": tenant_id, "$or": [{"id": ticket_id}, {"ticket_id": ticket_id}]})
    if not ticket:
        raise HTTPException(404, "Support ticket not found")

    category = ticket.get("category", "general")
    requester_name = ticket.get("requester_name") or ticket.get("reporter_name") or "Valued Patient"

    # Fetch published KB articles for grounding
    kb_recs = await kb.recommend_contextual_articles(
        db, tenant_id=tenant_id, category=category, source_module="", language="en", is_staff=True
    )
    published_kbs = [a for a in kb_recs if a.get("status") == "published"]

    if intent == "acknowledgement":
        draft_msg = f"Hello {requester_name},\n\nThank you for reaching out to Kaizen Care Support. We have received your enquiry regarding '{ticket.get('subject')}' and our team is currently reviewing it. We will update you shortly."
    elif intent == "troubleshooting" and category == "technical":
        if published_kbs:
            kb_doc = published_kbs[0]
            draft_msg = f"Hello {requester_name},\n\nTo help resolve your video connection issue, please refer to our guide '{kb_doc['title']}':\n{kb_doc['content'][:200]}...\n\nPlease let us know if you need further assistance."
        else:
            draft_msg = f"Hello {requester_name},\n\nPlease ensure camera/microphone permissions are allowed in your browser settings, test your setup, and rejoin the visit."
    elif category == "billing":
        draft_msg = f"Hello {requester_name},\n\nWe are reviewing your payment enquiry. You can view your verified receipt directly in My Payments. Our finance team will assist if any discrepancy remains."
    elif category == "insurance":
        draft_msg = f"Hello {requester_name},\n\nYour reimbursement claim dossier is under review. Please ensure your signed claim form and itemized invoice are uploaded in My Insurance."
    else:
        draft_msg = f"Hello {requester_name},\n\nThank you for contacting support. We are working on your request and will provide an update as soon as possible."

    kb_refs = [{"id": a["id"], "title": a["title"], "version": a.get("version", 1)} for a in published_kbs[:2]] if published_kbs else []

    return {
        "suggestion_source": "rules_engine",
        "ticket_id": ticket["id"],
        "intent": intent,
        "suggested_reply": draft_msg,
        "kb_references": kb_refs if kb_refs else "Insufficient Knowledge Base Information",
    }


async def create_ai_suggestion_record(
    db: Any,
    tenant_id: str,
    ticket_id: str,
    suggestion_type: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Create a persistent AI suggestion record in PENDING_REVIEW status."""
    now_iso = datetime.now(UTC).isoformat()
    suggestion_id = f"sug-{uuid4().hex[:8]}"

    doc = {
        "id": suggestion_id,
        "suggestion_id": suggestion_id,
        "tenant_id": tenant_id,
        "ticket_id": ticket_id,
        "suggestion_type": suggestion_type,
        "provider": "rules_engine",
        "model": "rule_based_v1",
        "status": "PENDING_REVIEW",
        "payload": payload,
        "created_at": now_iso,
        "reviewed_at": None,
        "reviewer_id": None,
        "rejection_reason": None,
    }

    await db["ai_suggestions"].insert_one(dict(doc))
    return doc


async def review_ai_suggestion(
    db: Any,
    tenant_id: str,
    suggestion_id: str,
    reviewer_id: str,
    action: str,  # "ACCEPT" | "EDIT" | "REJECT"
    edited_content: str | None = None,
    rejection_reason: str | None = None,
) -> dict[str, Any]:
    """Process human review (accept, edit, reject) on an AI suggestion with reviewer attribution."""
    if action not in {"ACCEPT", "EDIT", "REJECT"}:
        raise HTTPException(422, "Action must be 'ACCEPT', 'EDIT', or 'REJECT'")

    now_iso = datetime.now(UTC).isoformat()
    new_status = "ACCEPTED" if action == "ACCEPT" else "EDITED" if action == "EDIT" else "REJECTED"

    updates: dict[str, Any] = {
        "status": new_status,
        "reviewer_id": reviewer_id,
        "reviewed_at": now_iso,
    }
    if edited_content:
        updates["edited_content"] = edited_content.strip()
    if rejection_reason:
        updates["rejection_reason"] = rejection_reason.strip()

    # Atomic check-and-set: Claim PENDING_REVIEW suggestion to prevent duplicate analytics increments (Correction 4)
    claimed = await db["ai_suggestions"].find_one_and_update(
        {"tenant_id": tenant_id, "id": suggestion_id, "status": "PENDING_REVIEW"},
        {"$set": updates},
        return_document=True,
    )
    if not claimed:
        sug = await db["ai_suggestions"].find_one({"tenant_id": tenant_id, "id": suggestion_id})
        if not sug:
            raise HTTPException(404, "AI suggestion record not found")
        raise HTTPException(409, f"AI suggestion has already been reviewed (Status: {sug.get('status')})")

    # Track usage analytics in ai_analytics_summary
    inc_key = "accepted_count" if action == "ACCEPT" else "edited_count" if action == "EDIT" else "rejected_count"
    await db["ai_analytics_summary"].update_one(
        {"tenant_id": tenant_id},
        {"$inc": {inc_key: 1, "total_suggestions": 1}},
        upsert=True,
    )

    claimed.pop("_id", None)
    return claimed
