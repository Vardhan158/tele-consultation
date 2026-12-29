import asyncio
import os
from datetime import UTC, datetime
from typing import Any

from pymongo import ASCENDING, DESCENDING

from teleconsult.config.settings import get_settings
from teleconsult.kernel.mongodb.client import mongo_database
from teleconsult.modules.identity.auth_routes import password_hash

COLLECTIONS = {
    "users": {"bsonType": "object", "required": ["tenant_id", "email", "role"]},
    "patients": {"bsonType": "object", "required": ["tenant_id", "user_id"]},
    "doctors": {"bsonType": "object", "required": ["tenant_id", "user_id"]},
    "clinics": {"bsonType": "object", "required": ["tenant_id"]},
    "doctor_credentials": {"bsonType": "object", "required": ["tenant_id", "doctor_id"]},
    "doctor_availability": {"bsonType": "object", "required": ["tenant_id", "doctor_id", "starts_at"]},
    "doctor_availability_locks": {"bsonType": "object", "required": ["tenant_id", "doctor_id", "owner", "expires_at"]},
    "appointments": {"bsonType": "object", "required": ["tenant_id", "patient_id", "doctor_id", "starts_at"]},
    "consultation_sessions": {"bsonType": "object", "required": ["tenant_id", "appointment_id"]},
    "consultation_participants": {"bsonType": "object", "required": ["tenant_id", "session_id", "user_id"]},
    "video_session_events": {"bsonType": "object", "required": ["tenant_id", "session_id", "event_type"]},
    "payments": {"bsonType": "object", "required": ["tenant_id", "appointment_id"]},
    "payment_attempts": {"bsonType": "object", "required": ["tenant_id", "payment_id", "attempt_id"]},
    "payment_status_history": {"bsonType": "object", "required": ["tenant_id", "payment_id", "status"]},
    "payment_receipts": {"bsonType": "object", "required": ["tenant_id", "payment_id", "receipt_id"]},
    "refunds": {"bsonType": "object", "required": ["tenant_id", "payment_id"]},
    "refund_transactions": {"bsonType": "object", "required": ["tenant_id", "refund_id"]},
    "refund_policies": {"bsonType": "object", "required": ["tenant_id", "version", "rules"]},
    "payment_entitlements": {"bsonType": "object", "required": ["tenant_id", "payment_id", "lock_type"]},
    "appointment_resolutions": {"bsonType": "object", "required": ["tenant_id", "id", "appointment_id"]},
    "payout_adjustments": {"bsonType": "object", "required": ["tenant_id", "id", "payment_id"]},
    "payment_webhooks": {"bsonType": "object", "required": ["provider", "event_id"]},
    "clinical_notes": {"bsonType": "object", "required": ["tenant_id", "appointment_id", "author_id"]},
    "clinical_note_amendments": {"bsonType": "object", "required": ["tenant_id", "note_id", "author_id"]},
    "prescriptions": {"bsonType": "object", "required": ["tenant_id", "patient_id", "author_id"]},
    "consultation_summaries": {"bsonType": "object", "required": ["tenant_id", "appointment_id"]},
    "medical_records": {"bsonType": "object", "required": ["tenant_id", "patient_id"]},
    "follow_up_plans": {"bsonType": "object", "required": ["tenant_id", "patient_id"]},
    "followup_chats": {"bsonType": "object", "required": ["tenant_id", "appointment_id"]},
    "medical_intakes": {"bsonType": "object", "required": ["tenant_id", "patient_id", "id"]},
    "vitals_blood_pressure": {"bsonType": "object", "required": ["tenant_id", "patient_id", "systolic", "diastolic", "reading_at"]},
    "granular_consents": {"bsonType": "object", "required": ["tenant_id", "patient_id"]},
    "notifications": {"bsonType": "object", "required": ["tenant_id", "recipient_id"]},
    "notification_preferences": {"bsonType": "object", "required": ["tenant_id", "user_id"]},
    "consents": {"bsonType": "object", "required": ["tenant_id", "patient_id", "consent_type"]},
    "support_tickets": {"bsonType": "object", "required": ["tenant_id", "requester_id"]},
    "support_ticket_events": {"bsonType": "object", "required": ["tenant_id", "ticket_id", "action"]},
    "support_escalations": {"bsonType": "object", "required": ["tenant_id", "original_ticket_id", "destination_team"]},
    "support_departments": {"bsonType": "object", "required": ["tenant_id", "id", "key", "name", "modules"]},
    "secops_incidents": {"bsonType": "object", "required": ["tenant_id", "severity"]},
    "secops_incident_events": {"bsonType": "object", "required": ["tenant_id", "incident_id", "action"]},
    "secops_alerts": {"bsonType": "object", "required": ["tenant_id", "severity"]},
    "secops_health_logs": {"bsonType": "object", "required": ["tenant_id", "status"]},
    "secops_provider_status": {"bsonType": "object", "required": ["tenant_id", "provider_key"]},
    "secops_backups": {"bsonType": "object", "required": ["tenant_id", "backup_id"]},
    "secops_recovery_requests": {"bsonType": "object", "required": ["tenant_id", "request_id"]},
    "secops_events": {"bsonType": "object", "required": ["tenant_id", "action"]},
    "audit_logs": {"bsonType": "object", "required": ["tenant_id", "actor_id", "action"]},
    "blocked_dates": {"bsonType": "object", "required": ["tenant_id", "date"]},
    "user_sessions": {"bsonType": "object", "required": ["tenant_id", "user_id", "token_hash"]},
    "mfa_credentials": {"bsonType": "object", "required": ["tenant_id", "user_id"]},
    "user_settings": {"bsonType": "object", "required": ["tenant_id", "user_id"]},
    "recovery_tokens": {"bsonType": "object", "required": ["user_id", "token_hash"]},
    "data_requests": {"bsonType": "object", "required": ["tenant_id", "user_id", "request_type"]},
    "insurance_providers": {"bsonType": "object", "required": ["tenant_id", "provider_name", "provider_code", "country", "provider_type", "status"]},
    "patient_insurance_policies": {"bsonType": "object", "required": ["tenant_id", "patient_id", "provider_id", "policy_number", "status"]},
    "insurance_policies": {"bsonType": "object", "required": ["tenant_id", "patient_id", "provider_id", "policy_number", "policy_holder_name", "relationship", "start_date", "expiry_date", "status"]},
    "insurance_documents": {"bsonType": "object", "required": ["tenant_id", "patient_id", "file_name", "content_type", "storage_key"]},
    "insurance_claims": {"bsonType": "object", "required": ["tenant_id", "patient_id", "appointment_id", "status"]},
    "insurance_reimbursements": {"bsonType": "object", "required": ["tenant_id", "claim_id", "reimbursement_amount", "reimbursement_date"]},
}

INDEXES: dict[str, list[tuple[list[tuple[str, int]], dict[str, Any]]]] = {
    "users": [
        ([("tenant_id", ASCENDING), ("email", ASCENDING)], {"unique": True}),
        ([("tenant_id", ASCENDING), ("id", ASCENDING)], {"name": "idx_users_tenant_id_id"}),
        ([("tenant_id", ASCENDING), ("user_id", ASCENDING)], {"name": "idx_users_tenant_user_id"}),
        ([("tenant_id", ASCENDING), ("role", ASCENDING), ("department_ids", ASCENDING)], {"name": "idx_users_tenant_role_depts"}),
        ([("id", ASCENDING)], {"name": "idx_users_id"}),
    ],
    "patients": [
        ([("tenant_id", ASCENDING), ("user_id", ASCENDING)], {"name": "idx_patients_tenant_user_id"}),
        ([("tenant_id", ASCENDING), ("id", ASCENDING)], {"name": "idx_patients_tenant_id"}),
        ([("tenant_id", ASCENDING), ("user_account_id", ASCENDING)], {"name": "idx_patients_tenant_account_id"}),
    ],
    "doctors": [
        ([("tenant_id", ASCENDING), ("registration_number", ASCENDING)], {}),
        ([("tenant_id", ASCENDING), ("id", ASCENDING)], {"name": "idx_doctors_tenant_id"}),
        ([("tenant_id", ASCENDING), ("user_id", ASCENDING)], {"name": "idx_doctors_tenant_user_id"}),
        ([("tenant_id", ASCENDING), ("user_account_id", ASCENDING)], {"name": "idx_doctors_tenant_account_id"}),
        ([("tenant_id", ASCENDING), ("approval_status", ASCENDING), ("active", ASCENDING), ("suspended", ASCENDING), ("full_name", ASCENDING)], {"name": "idx_doctors_public_directory"}),
    ],
    "doctor_credentials": [
        (
            [("tenant_id", ASCENDING), ("doctor_id", ASCENDING), ("document_type", ASCENDING)],
            {"unique": True, "partialFilterExpression": {"document_type": {"$type": "string"}}},
        ),
        ([("tenant_id", ASCENDING), ("doctor_id", ASCENDING)], {}),
        ([("tenant_id", ASCENDING), ("registration_number", ASCENDING)], {}),
    ],
    "doctor_availability": [
        ([("tenant_id", ASCENDING), ("doctor_id", ASCENDING), ("starts_at", ASCENDING)], {}),
        (
            [("tenant_id", ASCENDING), ("doctor_id", ASCENDING), ("starts_at", ASCENDING)],
            {
                "name": "uq_active_doctor_availability_start",
                "unique": True,
                "partialFilterExpression": {
                    "status": {"$in": ["available", "reserved", "booked"]},
                },
            },
        ),
    ],
    "doctor_availability_locks": [
        (
            [("tenant_id", ASCENDING), ("doctor_id", ASCENDING)],
            {"name": "uq_doctor_availability_lock", "unique": True},
        ),
        ([("expires_at", ASCENDING)], {"name": "idx_doctor_availability_lock_expiry"}),
    ],
    "appointments": [
        ([("tenant_id", ASCENDING), ("doctor_id", ASCENDING), ("starts_at", ASCENDING)], {}),
        ([("tenant_id", ASCENDING), ("patient_id", ASCENDING), ("starts_at", ASCENDING)], {}),
        (
            [("tenant_id", ASCENDING), ("idempotency_key", ASCENDING)],
            {
                "name": "uq_appointment_idempotency_key",
                "unique": True,
                "partialFilterExpression": {"idempotency_key": {"$type": "string"}},
            },
        ),
        (
            [("tenant_id", ASCENDING), ("doctor_id", ASCENDING), ("starts_at", ASCENDING)],
            {
                "name": "uq_active_doctor_slot",
                "unique": True,
                "partialFilterExpression": {
                    "status": {"$in": ["requested", "pending_payment", "confirmed", "checked_in", "in_progress", "rescheduled"]}
                },
            },
        ),
        ([("tenant_id", ASCENDING), ("reschedule_chain_id", ASCENDING)], {"name": "idx_appointments_reschedule_chain"}),
        ([("tenant_id", ASCENDING), ("resolution_status", ASCENDING)], {"name": "idx_appointments_resolution_status"}),
    ],
    "consultation_sessions": [([("tenant_id", ASCENDING), ("appointment_id", ASCENDING)], {"unique": True})],
    "video_session_events": [([("tenant_id", ASCENDING), ("session_id", ASCENDING), ("event_at", DESCENDING)], {})],
    "payments": [
        ([("tenant_id", ASCENDING), ("provider_order_id", ASCENDING)], {"unique": True, "sparse": True}),
        ([("tenant_id", ASCENDING), ("idempotency_key", ASCENDING)], {"unique": True}),
        ([("tenant_id", ASCENDING), ("provider_transaction_id", ASCENDING)], {"unique": True, "sparse": True}),
        ([("tenant_id", ASCENDING), ("appointment_id", ASCENDING), ("created_at", DESCENDING)], {"name": "idx_payments_tenant_apt_created"}),
        ([("tenant_id", ASCENDING), ("patient_id", ASCENDING), ("created_at", DESCENDING)], {"name": "idx_payments_tenant_patient_created"}),
        ([("tenant_id", ASCENDING), ("status", ASCENDING), ("created_at", DESCENDING)], {"name": "idx_payments_tenant_status_created"}),
    ],
    "payment_attempts": [([("tenant_id", ASCENDING), ("payment_id", ASCENDING), ("attempt_id", ASCENDING)], {"unique": True})],
    "payment_status_history": [([("tenant_id", ASCENDING), ("payment_id", ASCENDING), ("occurred_at", DESCENDING)], {})],
    "payment_receipts": [([("tenant_id", ASCENDING), ("receipt_id", ASCENDING)], {"unique": True})],
    "payment_webhooks": [([("provider", ASCENDING), ("event_id", ASCENDING)], {"unique": True})],
    "refunds": [
        (
            [("tenant_id", ASCENDING), ("id", ASCENDING)],
            {
                "name": "uq_refunds_tenant_id_id",
                "unique": True,
                "partialFilterExpression": {"id": {"$type": "string"}},
            },
        ),
        (
            [("tenant_id", ASCENDING), ("idempotency_key", ASCENDING)],
            {
                "name": "uq_refund_idempotency_key",
                "unique": True,
                "partialFilterExpression": {"idempotency_key": {"$type": "string"}},
            },
        ),
        ([("tenant_id", ASCENDING), ("payment_id", ASCENDING), ("status", ASCENDING)], {}),
        ([("tenant_id", ASCENDING), ("appointment_id", ASCENDING), ("status", ASCENDING)], {}),
    ],
    "refund_transactions": [
        ([("tenant_id", ASCENDING), ("refund_id", ASCENDING)], {"unique": True}),
    ],
    "refund_policies": [
        ([("tenant_id", ASCENDING), ("version", ASCENDING)], {"name": "uq_refund_policy_tenant_version", "unique": True}),
        ([("tenant_id", ASCENDING), ("is_active", ASCENDING)], {"name": "idx_refund_policy_active"}),
    ],
    "payment_entitlements": [
        (
            [("tenant_id", ASCENDING), ("payment_id", ASCENDING)],
            {
                "name": "uq_payment_active_entitlement",
                "unique": True,
                "partialFilterExpression": {"active_lock": True},
            },
        ),
    ],
    "appointment_resolutions": [
        ([("tenant_id", ASCENDING), ("id", ASCENDING)], {"name": "uq_appointment_resolutions_id", "unique": True}),
        ([("tenant_id", ASCENDING), ("appointment_id", ASCENDING)], {}),
        ([("tenant_id", ASCENDING), ("ticket_id", ASCENDING)], {}),
        ([("tenant_id", ASCENDING), ("status", ASCENDING)], {}),
    ],
    "payout_adjustments": [
        ([("tenant_id", ASCENDING), ("id", ASCENDING)], {"name": "uq_payout_adjustments_id", "unique": True}),
        ([("tenant_id", ASCENDING), ("payment_id", ASCENDING)], {}),
        ([("tenant_id", ASCENDING), ("doctor_id", ASCENDING), ("created_at", DESCENDING)], {}),
    ],
    "clinical_notes": [([("tenant_id", ASCENDING), ("appointment_id", ASCENDING)], {})],
    "prescriptions": [
        ([("tenant_id", ASCENDING), ("patient_id", ASCENDING), ("created_at", DESCENDING)], {"name": "idx_prescriptions_patient_created"}),
        ([("tenant_id", ASCENDING), ("appointment_id", ASCENDING)], {"name": "idx_prescriptions_appointment"}),
    ],
    "consultation_summaries": [
        ([("tenant_id", ASCENDING), ("patient_id", ASCENDING), ("created_at", DESCENDING)], {"name": "idx_summaries_patient_created"}),
        ([("tenant_id", ASCENDING), ("appointment_id", ASCENDING)], {"name": "idx_summaries_appointment"}),
    ],
    "follow_up_plans": [
        ([("tenant_id", ASCENDING), ("patient_id", ASCENDING), ("created_at", DESCENDING)], {"name": "idx_followups_patient_created"}),
        ([("tenant_id", ASCENDING), ("appointment_id", ASCENDING)], {"name": "idx_followups_appointment"}),
        (
            [("tenant_id", ASCENDING), ("id", ASCENDING)],
            {
                "name": "uq_followups_tenant_id",
                "unique": True,
                "partialFilterExpression": {"id": {"$type": "string"}},
            },
        ),
    ],
    "followup_chats": [
        ([("tenant_id", ASCENDING), ("appointment_id", ASCENDING), ("created_at", ASCENDING)], {"name": "idx_followup_chats_apt_created"}),
    ],
    "medical_intakes": [
        ([("tenant_id", ASCENDING), ("patient_id", ASCENDING), ("submitted_at", DESCENDING)], {"name": "idx_medical_intakes_patient_submitted"}),
        (
            [("tenant_id", ASCENDING), ("id", ASCENDING)],
            {
                "name": "uq_medical_intakes_tenant_id",
                "unique": True,
                "partialFilterExpression": {"id": {"$type": "string"}},
            },
        ),
        (
            [("tenant_id", ASCENDING), ("idempotency_key", ASCENDING)],
            {
                "name": "uq_medical_intakes_idempotency",
                "unique": True,
                "partialFilterExpression": {"idempotency_key": {"$type": "string"}},
            },
        ),
    ],
    "vitals_blood_pressure": [
        ([("tenant_id", ASCENDING), ("patient_id", ASCENDING), ("reading_at", ASCENDING)], {"name": "idx_vitals_bp_patient_reading"}),
        (
            [("tenant_id", ASCENDING), ("id", ASCENDING)],
            {
                "name": "uq_vitals_bp_tenant_id",
                "unique": True,
                "partialFilterExpression": {"id": {"$type": "string"}},
            },
        ),
    ],
    "granular_consents": [
        ([("tenant_id", ASCENDING), ("patient_id", ASCENDING), ("created_at", DESCENDING)], {"name": "idx_granular_consents_patient_created"}),
    ],
    "recovery_tokens": [
        ([("token_hash", ASCENDING)], {"name": "idx_recovery_tokens_hash"}),
        ([("expires_at", ASCENDING)], {"expireAfterSeconds": 0, "name": "ttl_recovery_tokens_expires"}),
    ],
    "medical_records": [
        ([("tenant_id", ASCENDING), ("patient_id", ASCENDING), ("created_at", DESCENDING)], {}),
        ([("tenant_id", ASCENDING), ("appointment_id", ASCENDING)], {"name": "idx_medical_records_appointment"}),
    ],
    "user_settings": [
        ([("tenant_id", ASCENDING), ("user_id", ASCENDING)], {"name": "idx_user_settings_tenant_user"}),
    ],
    "clinic_settings": [
        ([("tenant_id", ASCENDING)], {"name": "idx_clinic_settings_tenant"}),
    ],
    "services": [
        ([("tenant_id", ASCENDING), ("active", ASCENDING)], {"name": "idx_services_tenant_active"}),
    ],
    "user_sessions": [
        ([("tenant_id", ASCENDING), ("token_hash", ASCENDING)], {"unique": True}),
        ([("token_hash", ASCENDING)], {"name": "idx_user_sessions_token_hash"}),
        ([("tenant_id", ASCENDING), ("user_id", ASCENDING), ("revoked_at", ASCENDING)], {"name": "idx_user_sessions_tenant_user_revoked"}),
    ],
    "support_tickets": [
        ([("tenant_id", ASCENDING), ("id", ASCENDING)], {"unique": True}),
        (
            [("tenant_id", ASCENDING), ("idempotency_key", ASCENDING)],
            {
                "unique": True,
                "name": "uq_support_tickets_idempotency_key",
                "partialFilterExpression": {"idempotency_key": {"$type": "string"}},
            },
        ),
        ([("tenant_id", ASCENDING), ("requester_id", ASCENDING), ("created_at", DESCENDING)], {}),
        ([("tenant_id", ASCENDING), ("status", ASCENDING), ("created_at", DESCENDING)], {}),
        ([("tenant_id", ASCENDING), ("department_id", ASCENDING), ("created_at", DESCENDING)], {}),
        ([("tenant_id", ASCENDING), ("assigned_to", ASCENDING), ("created_at", DESCENDING)], {}),
        ([("tenant_id", ASCENDING), ("assigned_to", ASCENDING), ("status", ASCENDING)], {"name": "idx_support_tickets_assigned_status"}),
        ([("tenant_id", ASCENDING), ("clinic_id", ASCENDING), ("created_at", DESCENDING)], {"name": "idx_support_tickets_clinic_created"}),
    ],
    "support_ticket_events": [
        (
            [("tenant_id", ASCENDING), ("sla_dedup_id", ASCENDING)],
            {
                "unique": True,
                "name": "uq_ticket_events_sla_dedup",
                "partialFilterExpression": {"sla_dedup_id": {"$type": "string"}},
            },
        ),
        ([("tenant_id", ASCENDING), ("ticket_id", ASCENDING), ("created_at", ASCENDING)], {}),
    ],
    "ticket_attachments": [
        ([("tenant_id", ASCENDING), ("ticket_id", ASCENDING), ("id", ASCENDING)], {"unique": True}),
    ],
    "support_departments": [
        ([("tenant_id", ASCENDING), ("key", ASCENDING)], {"unique": True}),
        ([("tenant_id", ASCENDING), ("id", ASCENDING)], {"unique": True}),
    ],
    "support_escalations": [
        ([("tenant_id", ASCENDING), ("id", ASCENDING)], {"unique": True}),
        ([("tenant_id", ASCENDING), ("original_ticket_id", ASCENDING)], {"unique": True}),
        ([("tenant_id", ASCENDING), ("status", ASCENDING), ("created_at", DESCENDING)], {}),
        ([("tenant_id", ASCENDING), ("incident_id", ASCENDING)], {}),
    ],
    "clinics": [([("tenant_id", ASCENDING), ("clinic_id", ASCENDING)], {"unique": True, "sparse": True})],
    "audit_logs": [
        ([("tenant_id", ASCENDING), ("created_at", DESCENDING)], {}),
        ([("tenant_id", ASCENDING), ("occurred_at", DESCENDING)], {"name": "idx_audit_logs_tenant_occurred"}),
        ([("tenant_id", ASCENDING), ("actor_id", ASCENDING), ("created_at", DESCENDING)], {"name": "idx_audit_logs_tenant_actor_created"}),
    ],
    "video_sessions": [
        ([("tenant_id", ASCENDING), ("status", ASCENDING)], {"name": "idx_video_sessions_tenant_status"}),
        ([("tenant_id", ASCENDING), ("appointment_id", ASCENDING)], {"name": "idx_video_sessions_tenant_apt"}),
    ],
    "urgent_care_queue": [
        ([("tenant_id", ASCENDING), ("status", ASCENDING)], {"name": "idx_urgent_care_tenant_status"}),
    ],
    "secops_incidents": [
        ([("tenant_id", ASCENDING), ("status", ASCENDING), ("created_at", DESCENDING)], {"name": "idx_secops_incidents_status"}),
    ],
    "secops_alerts": [
        ([("tenant_id", ASCENDING), ("status", ASCENDING), ("created_at", DESCENDING)], {"name": "idx_secops_alerts_status"}),
    ],
    "secops_events": [
        ([("tenant_id", ASCENDING), ("created_at", DESCENDING)], {"name": "idx_secops_events_created"}),
        ([("tenant_id", ASCENDING), ("status", ASCENDING), ("severity", ASCENDING), ("created_at", DESCENDING)], {"name": "idx_secops_events_filter"}),
    ],
    "secops_health_logs": [
        ([("tenant_id", ASCENDING), ("created_at", DESCENDING)], {"name": "idx_secops_health_logs_created"}),
    ],
    "secops_provider_status": [
        ([("tenant_id", ASCENDING), ("provider_key", ASCENDING)], {"name": "idx_secops_provider_key"}),
    ],
    "secops_backups": [
        ([("tenant_id", ASCENDING), ("created_at", DESCENDING)], {"name": "idx_secops_backups_created"}),
    ],
    "secops_recovery_requests": [
        ([("tenant_id", ASCENDING), ("created_at", DESCENDING)], {"name": "idx_secops_recovery_created"}),
    ],
    "video_telemetry_samples": [([("created_at", ASCENDING)], {"expireAfterSeconds": 2592000})],
    "knowledge_base_articles": [
        ([("tenant_id", ASCENDING), ("id", ASCENDING)], {"unique": True}),
        ([("tenant_id", ASCENDING), ("translation_group_id", ASCENDING), ("language", ASCENDING)], {"unique": True}),
        ([("tenant_id", ASCENDING), ("status", ASCENDING), ("category", ASCENDING)], {}),
    ],
    "knowledge_base_feedback": [
        ([("tenant_id", ASCENDING), ("id", ASCENDING)], {"unique": True}),
    ],
    "knowledge_base_article_revisions": [
        ([("tenant_id", ASCENDING), ("id", ASCENDING)], {"unique": True}),
        ([("tenant_id", ASCENDING), ("article_id", ASCENDING), ("version", ASCENDING)], {"unique": True}),
    ],
    "support_outbox_events": [
        ([("tenant_id", ASCENDING), ("status", ASCENDING), ("next_retry_at", ASCENDING)], {}),
    ],
    "ai_suggestions": [
        ([("tenant_id", ASCENDING), ("id", ASCENDING)], {"unique": True}),
        ([("tenant_id", ASCENDING), ("ticket_id", ASCENDING)], {}),
    ],
    "ai_assistance_config": [
        ([("tenant_id", ASCENDING)], {"unique": True}),
    ],
    "blocked_dates": [([("tenant_id", ASCENDING), ("date", ASCENDING)], {"unique": True})],
    "notifications": [
        ([("tenant_id", ASCENDING), ("recipient_id", ASCENDING), ("created_at", DESCENDING)], {}),
        ([("tenant_id", ASCENDING), ("patient_id", ASCENDING), ("created_at", DESCENDING)], {"name": "idx_notifications_patient_created"}),
        ([("tenant_id", ASCENDING), ("recipient_id", ASCENDING), ("read_at", ASCENDING)], {"name": "idx_notifications_recipient_unread"}),
        (
            [("tenant_id", ASCENDING), ("dedup_key", ASCENDING)],
            {
                "name": "uq_notification_dedup_key",
                "unique": True,
                "partialFilterExpression": {"dedup_key": {"$type": "string"}},
            },
        ),
    ],
    "consents": [
        ([("tenant_id", ASCENDING), ("patient_id", ASCENDING), ("consent_type", ASCENDING)], {}),
        ([("tenant_id", ASCENDING), ("appointment_id", ASCENDING), ("consent_type", ASCENDING)], {}),
    ],
    "doctor_payout_ledger": [
        ([("tenant_id", ASCENDING), ("payment_id", ASCENDING)], {"unique": True}),
        ([("tenant_id", ASCENDING), ("doctor_id", ASCENDING), ("created_at", DESCENDING)], {}),
        ([("tenant_id", ASCENDING), ("appointment_id", ASCENDING)], {}),
    ],
    "rate_limit_events": [
        ([("expires_at", ASCENDING)], {"expireAfterSeconds": 0}),
        ([("client_ip", ASCENDING), ("tier", ASCENDING), ("timestamp", DESCENDING)], {}),
        (
            [("client_ip", ASCENDING), ("tier", ASCENDING), ("bucket", ASCENDING)],
            {
                "unique": True,
                "partialFilterExpression": {"bucket": {"$exists": True}},
                "name": "uq_rate_limit_bucket",
            },
        ),
    ],
    "insurance_providers": [
        ([("tenant_id", ASCENDING), ("provider_code", ASCENDING)], {"unique": True}),
        ([("tenant_id", ASCENDING), ("status", ASCENDING)], {}),
        ([("tenant_id", ASCENDING), ("provider_type", ASCENDING)], {}),
        ([("tenant_id", ASCENDING), ("created_at", DESCENDING)], {}),
        ([("tenant_id", ASCENDING), ("status", ASCENDING), ("provider_type", ASCENDING), ("created_at", DESCENDING)], {"name": "idx_insurance_providers_tenant_status_type_created"}),
    ],
    "worker_leases": [
        ([("key", ASCENDING)], {"unique": True, "name": "uq_worker_leases_key"}),
        ([("expires_at", ASCENDING)], {"expireAfterSeconds": 0, "name": "ttl_worker_leases_expires"}),
    ],
    "patient_insurance_policies": [
        ([("tenant_id", ASCENDING), ("patient_id", ASCENDING), ("created_at", DESCENDING)], {}),
        ([("tenant_id", ASCENDING), ("status", ASCENDING)], {}),
    ],
    "insurance_policies": [
        ([("tenant_id", ASCENDING), ("patient_id", ASCENDING), ("policy_number", ASCENDING)], {"unique": True}),
        ([("tenant_id", ASCENDING), ("patient_id", ASCENDING), ("created_at", DESCENDING)], {}),
        ([("tenant_id", ASCENDING), ("status", ASCENDING)], {}),
    ],
    "insurance_documents": [
        ([("tenant_id", ASCENDING), ("patient_id", ASCENDING), ("created_at", DESCENDING)], {}),
        ([("tenant_id", ASCENDING), ("policy_id", ASCENDING)], {}),
        ([("tenant_id", ASCENDING), ("appointment_id", ASCENDING)], {}),
    ],
    "insurance_claims": [
        ([("tenant_id", ASCENDING), ("appointment_id", ASCENDING)], {}),
        ([("tenant_id", ASCENDING), ("patient_id", ASCENDING), ("created_at", DESCENDING)], {}),
        ([("tenant_id", ASCENDING), ("status", ASCENDING)], {}),
        ([("tenant_id", ASCENDING), ("policy_id", ASCENDING)], {}),
    ],
    "insurance_reimbursements": [
        ([("tenant_id", ASCENDING), ("claim_id", ASCENDING), ("created_at", DESCENDING)], {}),
        ([("tenant_id", ASCENDING), ("claim_id", ASCENDING), ("payment_reference", ASCENDING)], {"unique": True, "sparse": True}),
        ([("tenant_id", ASCENDING), ("patient_id", ASCENDING), ("created_at", DESCENDING)], {}),
    ],
}


_INSECURE_PLACEHOLDER_PASSWORDS = frozenset({
    "AdminPassword123!",
    "PlatformPassword123!",
    "Password123!",
    "changeme",
    "admin",
    "password",
})


async def _provision_admin_if_missing(
    db: Any,
    *,
    tenant_id: str,
    user_id: str,
    email: str,
    password: str,
    full_name: str,
    mobile_number: str,
    role: str,
    is_prod: bool,
    now_dt: datetime,
) -> None:
    import logging

    logger = logging.getLogger("teleconsult.bootstrap")
    users_col = db["users"]
    clean_email = (email or "").strip().lower()
    if not clean_email or not password:
        if hasattr(users_col, "find_one"):
            existing_role = await users_col.find_one({"tenant_id": tenant_id, "role": role})
            if existing_role is None:
                logger.warning(
                    "Skipping %s bootstrap provisioning: email/password environment variables not configured.",
                    role,
                )
        return

    if hasattr(users_col, "find_one"):
        existing = await users_col.find_one({
            "tenant_id": tenant_id,
            "$or": [{"email": clean_email}, {"id": user_id}],
        })
        if existing is not None:
            # Never overwrite existing password_hash, id, role, verified_at, or account state on restart.
            return

    if is_prod:
        from teleconsult.modules.identity.auth_routes import validate_password_strength

        if password in _INSECURE_PLACEHOLDER_PASSWORDS:
            raise RuntimeError(
                f"Refusing to provision production {role} account with insecure placeholder password."
            )
        strength_err = validate_password_strength(password, email=clean_email, full_name=full_name)
        if strength_err:
            raise RuntimeError(
                f"Refusing to provision production {role} account: {strength_err}"
            )

    admin_doc = {
        "id": user_id,
        "user_id": user_id,
        "tenant_id": tenant_id,
        "full_name": full_name,
        "email": clean_email,
        "mobile_number": mobile_number,
        "password_hash": password_hash(password),
        "role": role,
        "active": True,
        "mfa_enabled": False,
        "must_change_password": False,
        "verified_at": now_dt,
        "created_at": now_dt,
    }
    await users_col.update_one(
        {"tenant_id": tenant_id, "email": clean_email},
        {"$setOnInsert": admin_doc},
        upsert=True,
    )
    logger.info("Provisioned initial %s account (%s) for tenant %s.", role, clean_email, tenant_id)


async def ensure_clinic_seeded(db: Any = None) -> None:
    db = mongo_database.database() if db is None else db
    settings = get_settings()
    tenant_id = settings.default_tenant_id or "1"
    is_prod = (settings.environment or "").strip().lower() in {"prod", "production", "staging"}
    now_dt = datetime.now(UTC)
    now_iso = now_dt.isoformat()

    admin_email = (os.getenv("CLINIC_ADMIN_EMAIL") or "").strip().lower()
    admin_password = os.getenv("CLINIC_ADMIN_PASSWORD") or ""
    platform_admin_email = (os.getenv("PLATFORM_ADMIN_EMAIL") or "").strip().lower()
    platform_admin_password = os.getenv("PLATFORM_ADMIN_PASSWORD") or ""

    clinic_name = os.getenv("CLINIC_NAME", "Kaizen Care Telehealth Center")
    clinic_tz = os.getenv("CLINIC_TIMEZONE", "Asia/Kolkata")
    clinic_address = os.getenv("CLINIC_ADDRESS", "Kaizen Care Health Tower, MG Road, Bengaluru, Karnataka 560001, India")
    clinic_contact_email = os.getenv("CLINIC_CONTACT_EMAIL", "support@kaizencare.in")
    clinic_contact_phone = os.getenv("CLINIC_CONTACT_PHONE", "+91 80 4567 8900")
    clinic_hours = os.getenv("CLINIC_OPERATING_HOURS", "Mon - Sat: 08:00 AM - 08:00 PM IST")

    clinic_settings_doc = {
        "tenant_id": tenant_id,
        "clinic_name": clinic_name,
        "address": clinic_address,
        "contact_email": clinic_contact_email,
        "contact_phone": clinic_contact_phone,
        "timezone": clinic_tz,
        "cancellation_deadline_hours": 24,
        "intake_policy": "clinic_configured",
        "prescriptions_enabled": True,
        "operating_hours": clinic_hours,
        "authorized_administrators": [admin_email] if admin_email else [],
        "email_alerts_new_doctor": True,
        "email_alerts_daily_summary": True,
        "email_alerts_payment_failures": True,
        "appointment_types": [{"label": "First Consultation, Follow-up Consultation, Second Opinion, Emergency Consultation, Routine Checkup", "enabled": True}],
        "visit_formats": [{"label": "Video consultation, Audio consultation", "enabled": True}],
        "updated_at": now_iso,
    }
    clinic_id = "clinic-001"
    clinic_doc = {
        "id": clinic_id,
        "clinic_id": clinic_id,
        "tenant_id": tenant_id,
        "name": clinic_name,
        "clinic_name": clinic_name,
        "address": clinic_address,
        "contact_email": clinic_contact_email,
        "contact_phone": clinic_contact_phone,
        "timezone": clinic_tz,
        "operating_hours": clinic_hours,
        "active": True,
        "status": "active",
        "created_at": now_iso,
        "updated_at": now_iso,
    }

    async def _seed_clinic_if_missing() -> None:
        clinics_col = db["clinics"]
        if hasattr(clinics_col, "find_one"):
            if await clinics_col.find_one({"tenant_id": tenant_id}) is not None:
                return
        await clinics_col.update_one(
            {"tenant_id": tenant_id},
            {"$setOnInsert": clinic_doc},
            upsert=True,
        )

    async def _seed_settings_if_missing() -> None:
        settings_col = db["clinic_settings"]
        if hasattr(settings_col, "find_one"):
            if await settings_col.find_one({"tenant_id": tenant_id}) is not None:
                return
        await settings_col.update_one(
            {"tenant_id": tenant_id},
            {"$setOnInsert": clinic_settings_doc},
            upsert=True,
        )

    await asyncio.gather(
        _seed_clinic_if_missing(),
        _seed_settings_if_missing(),
        _provision_admin_if_missing(
            db,
            tenant_id=tenant_id,
            user_id="00000000-0000-0000-0000-000000000001",
            email=admin_email,
            password=admin_password,
            full_name="Clinic Administrator",
            mobile_number="0000000000",
            role="clinic_admin",
            is_prod=is_prod,
            now_dt=now_dt,
        ),
        _provision_admin_if_missing(
            db,
            tenant_id=tenant_id,
            user_id="00000000-0000-0000-0000-000000000009",
            email=platform_admin_email,
            password=platform_admin_password,
            full_name="Platform Administrator",
            mobile_number="0000000009",
            role="platform_admin",
            is_prod=is_prod,
            now_dt=now_dt,
        ),
    )
    if not is_prod:
        from teleconsult.kernel.mongodb.in_memory import seed_enterprise_defaults
        await seed_enterprise_defaults(db)


async def ensure_schema(db: Any = None) -> dict[str, Any]:
    import asyncio

    from pymongo import IndexModel

    db = mongo_database.database() if db is None else db
    existing = set(await db.list_collection_names())
    created: list[str] = []
    sem = asyncio.Semaphore(10)

    async def _setup_collection(name: str, validator: dict[str, Any]) -> None:
        async with sem:
            if name not in existing:
                try:
                    await db.create_collection(name, validator={"$jsonSchema": validator}, validationLevel="strict")
                    created.append(name)
                except Exception:
                    pass
            else:
                try:
                    await db.command({"collMod": name, "validator": {"$jsonSchema": validator}, "validationLevel": "strict"})
                except Exception:
                    pass

            if name == "appointments" and hasattr(db[name], "index_information"):
                indexes = await db[name].index_information()
                idempotency_key = [("tenant_id", ASCENDING), ("idempotency_key", ASCENDING)]
                for index_name, index_spec in indexes.items():
                    index_fields = [(key, direction) for key, direction in index_spec.get("key", [])]
                    if (
                        index_spec.get("unique")
                        and index_fields == idempotency_key
                        and (
                            index_name != "uq_appointment_idempotency_key"
                            or index_spec.get("partialFilterExpression")
                            != {"idempotency_key": {"$type": "string"}}
                        )
                    ):
                        await db[name].drop_index(index_name)

            if name == "refunds" and hasattr(db[name], "index_information"):
                indexes = await db[name].index_information()
                legacy_refund_key = [("tenant_id", ASCENDING), ("payment_id", ASCENDING)]
                for index_name, index_spec in indexes.items():
                    index_fields = [(key, direction) for key, direction in index_spec.get("key", [])]
                    if index_spec.get("unique") and index_fields == legacy_refund_key:
                        await db[name].drop_index(index_name)

            if name == "doctor_credentials" and hasattr(db[name], "index_information") and hasattr(db[name], "drop_index"):
                try:
                    existing_indexes = await db[name].index_information()
                    legacy_idx = existing_indexes.get("tenant_id_1_registration_number_1")
                    if isinstance(legacy_idx, dict) and legacy_idx.get("unique"):
                        await db[name].drop_index("tenant_id_1_registration_number_1")
                except Exception:
                    pass

            specs = INDEXES.get(name, [])
            if specs:
                if name == "doctor_credentials":
                    try:
                        docs = await db["doctor_credentials"].find({}, projection={"_id": 1, "registration_number": 1, "tenant_id": 1}).to_list(10000)
                        seen = set()
                        for doc in docs:
                            reg = doc.get("registration_number")
                            tid = doc.get("tenant_id")
                            if reg:
                                key = (tid, reg)
                                if key in seen:
                                    await db["doctor_credentials"].delete_one({"_id": doc["_id"]})
                                else:
                                    seen.add(key)
                    except Exception:
                        pass
                try:
                    await db[name].create_indexes([
                        IndexModel(keys, **options) for keys, options in specs
                    ])
                except Exception as e:
                    import logging
                    logging.getLogger("uvicorn").warning(f"Index creation warning for collection {name}: {e}")

    await asyncio.gather(*(_setup_collection(name, validator) for name, validator in COLLECTIONS.items()))

    # Also ensure indexes for collections present in INDEXES that aren't in COLLECTIONS (e.g., services, clinic_settings, rate_limit_events, knowledge_base_*, etc.)
    extra_indexed = [name for name in INDEXES if name not in COLLECTIONS]
    async def _setup_extra_indexes(name: str) -> None:
        async with sem:
            specs = INDEXES.get(name, [])
            if specs:
                try:
                    await db[name].create_indexes([IndexModel(keys, **options) for keys, options in specs])
                except Exception as e:
                    import logging
                    logging.getLogger("uvicorn").warning(f"Index creation warning for collection {name}: {e}")

    if extra_indexed:
        await asyncio.gather(*(_setup_extra_indexes(name) for name in extra_indexed))

    await ensure_clinic_seeded(db)
    return {"collections": len(COLLECTIONS), "created": created, "indexed": len(INDEXES)}
