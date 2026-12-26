"""Isolated unit tests for Doctor Earnings, Commercial Commission, Statutory TDS & Payout Ledger."""

from __future__ import annotations

import csv
import io
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

import teleconsult.kernel.mongodb.client as mc
from teleconsult.config.settings import get_settings
from teleconsult.main import create_app
from teleconsult.services.payout_ledger import (
    compute_verified_payout_ledger,
    evaluate_tds_for_entry,
    get_statutory_194j_threshold_paise,
    record_doctor_payout_ledger_entry,
    resolve_commercial_terms,
    sync_payout_ledger_reversal,
)


class InMemoryCursor:
    def __init__(self, docs):
        self._docs = list(docs)
        self._idx = 0

    def sort(self, *args, **kwargs):
        return self

    def limit(self, *args, **kwargs):
        return self

    def skip(self, *args, **kwargs):
        return self

    async def to_list(self, limit=None):
        return list(self._docs[:limit] if limit else self._docs)

    def __iter__(self):
        return iter(self._docs)

    def __aiter__(self):
        self._idx = 0
        return self

    async def __anext__(self):
        if self._idx < len(self._docs):
            item = self._docs[self._idx]
            self._idx += 1
            return item
        raise StopAsyncIteration


class InMemoryCollection:
    def __init__(self):
        self.docs = []

    async def find_one(self, query):
        for doc in self.docs:
            if self._matches(doc, query):
                return dict(doc)
        return None

    def find(self, query=None):
        query = query or {}
        matches = [dict(d) for d in self.docs if self._matches(d, query)]
        return InMemoryCursor(matches)

    async def count_documents(self, query=None):
        query = query or {}
        return sum(1 for d in self.docs if self._matches(d, query))

    async def insert_one(self, doc):
        d = dict(doc)
        if "id" not in d:
            d["id"] = str(uuid4())
        self.docs.append(d)
        return type("Result", (), {"inserted_id": d["id"]})()

    async def update_one(self, query, update, upsert=False):
        for doc in self.docs:
            if self._matches(doc, query):
                if "$set" in update:
                    doc.update(update["$set"])
                return type("Result", (), {"matched_count": 1})()
        if upsert:
            new_doc = dict(query)
            if "$set" in update:
                new_doc.update(update["$set"])
            if "id" not in new_doc:
                new_doc["id"] = str(uuid4())
            self.docs.append(new_doc)
            return type("Result", (), {"matched_count": 1})()
        return type("Result", (), {"matched_count": 0})()

    async def update_many(self, query, update):
        matched = 0
        for doc in self.docs:
            if self._matches(doc, query):
                matched += 1
                if "$set" in update:
                    doc.update(update["$set"])
        return type("Result", (), {"matched_count": matched})()

    def _matches(self, doc, query):
        for k, v in query.items():
            if k == "$or":
                if not any(self._matches(doc, sub) for sub in v):
                    return False
            elif k == "tenant_id" and str(doc.get("tenant_id")) != str(v):
                return False
            elif isinstance(v, dict):
                if "$in" in v and doc.get(k) not in v["$in"]:
                    return False
                if "$nin" in v and doc.get(k) in v["$nin"]:
                    return False
            elif doc.get(k) != v:
                return False
        return True


class InMemoryDatabase:
    def __init__(self):
        self.collections = {}

    def __getitem__(self, name):
        if name not in self.collections:
            self.collections[name] = InMemoryCollection()
        return self.collections[name]

    def __contains__(self, name):
        return True


@pytest.fixture
def isolated_db(monkeypatch):
    db = InMemoryDatabase()
    monkeypatch.setattr(type(mc.mongo_database), "enabled", property(lambda self: True))
    monkeypatch.setattr(mc.mongo_database, "database", lambda: db)
    monkeypatch.setattr(get_settings(), "mongodb_enabled", True)
    monkeypatch.setattr(get_settings(), "environment", "dev")
    return db


def test_commercial_terms_resolution_never_hardcodes_15_percent():
    # 1. Unconfigured returns 0% (not hardcoded 15%)
    unconf = resolve_commercial_terms(patient_paid_paise=55_000)
    assert unconf["platform_fee_paise"] == 0
    assert unconf["platform_fee_rate"] == 0.0
    assert unconf["doctor_gross_fee_paise"] == 55_000
    assert unconf["taxable_gross_paise"] == 55_000
    assert unconf["commercial_source"] == "unconfigured"

    # 2. Checkout fee split: ₹500 doctor fee + ₹50 platform convenience fee = ₹550
    # Taxable amount for doctor TDS must be ₹500 (50,000 paise), NOT ₹550
    split = resolve_commercial_terms(
        patient_paid_paise=55_000,
        payment={"base_fee_paise": 50_000, "platform_fee_paise": 5_000},
    )
    assert split["platform_fee_paise"] == 5_000
    assert split["doctor_gross_fee_paise"] == 50_000
    assert split["taxable_gross_paise"] == 50_000
    assert split["commercial_source"] == "checkout_fee_split"

    # 3. Doctor contract commission (12%) takes precedence over clinic terms (20%)
    doc_terms = resolve_commercial_terms(
        patient_paid_paise=100_000,
        doctor={"commission_rate": 0.12},
        clinic_settings={"commercial_terms": {"platform_commission_rate": 0.20}},
    )
    assert doc_terms["platform_fee_paise"] == 12_000
    assert doc_terms["doctor_gross_fee_paise"] == 88_000
    assert doc_terms["taxable_gross_paise"] == 88_000
    assert doc_terms["commercial_source"] == "doctor_contract"


def test_statutory_fy_thresholds_and_tds_rules():
    # Finance Act 2025 raised 194J threshold from ₹30,000 to ₹50,000 starting FY 2025-26
    assert get_statutory_194j_threshold_paise("2024-2025") == 3_000_000
    assert get_statutory_194j_threshold_paise("2025-2026") == 5_000_000
    assert get_statutory_194j_threshold_paise("2026-2027") == 5_000_000

    # 1. Below FY threshold -> 0% TDS
    below = evaluate_tds_for_entry(
        entry_taxable_paise=2_000_000,  # ₹20,000
        prior_fy_taxable_paise=0,
        financial_year="2026-2027",
        doctor={"pan_number": "ABCDE1234F", "pan_verified": True},
    )
    assert below["tds_withheld_paise"] == 0
    assert below["tds_rate"] == 0.0
    assert below["tax_deduction_status"] == "below_threshold"
    assert below["threshold_crossed"] is False

    # 2. Crosses ₹50,000 FY threshold with valid PAN -> 10% Section 194J on excess
    cross_pan = evaluate_tds_for_entry(
        entry_taxable_paise=2_500_000,  # ₹25,000 -> cumulative ₹65,000, excess ₹15,000
        prior_fy_taxable_paise=4_000_000,
        financial_year="2026-2027",
        doctor={"pan_number": "ABCDE1234F", "pan_verified": True},
    )
    assert cross_pan["tds_section"] == "194J"
    assert cross_pan["tds_rate"] == 0.10
    assert cross_pan["taxable_amount_paise"] == 1_500_000
    assert cross_pan["tds_withheld_paise"] == 150_000  # ₹1,500
    assert cross_pan["tax_deduction_status"] == "deducted_194j"

    # 3. Crosses ₹50,000 FY threshold WITHOUT valid PAN -> 20% Section 206AA
    no_pan = evaluate_tds_for_entry(
        entry_taxable_paise=1_000_000,
        prior_fy_taxable_paise=5_500_000,
        financial_year="2026-2027",
        doctor={"pan_number": None},
    )
    assert no_pan["tds_section"] == "206AA"
    assert no_pan["tds_rate"] == 0.20
    assert no_pan["tds_withheld_paise"] == 200_000  # 20% of ₹10,000
    assert no_pan["tax_deduction_status"] == "deducted_206aa_no_pan"

    # 4. Section 197 LDC lower deduction (2%)
    ldc = evaluate_tds_for_entry(
        entry_taxable_paise=1_000_000,
        prior_fy_taxable_paise=5_500_000,
        financial_year="2026-2027",
        doctor={"pan_number": "ABCDE1234F", "pan_verified": True, "ldc_rate": 0.02},
    )
    assert ldc["tds_section"] == "197/194J"
    assert ldc["tds_rate"] == 0.02
    assert ldc["tds_withheld_paise"] == 20_000
    assert ldc["tax_deduction_status"] == "lower_deduction_applied"

    # 5. TDS exempt doctor
    exempt = evaluate_tds_for_entry(
        entry_taxable_paise=1_000_000,
        prior_fy_taxable_paise=5_500_000,
        financial_year="2026-2027",
        doctor={"tds_exempt": True},
    )
    assert exempt["tds_withheld_paise"] == 0
    assert exempt["tax_deduction_status"] == "tds_exempt"


@pytest.mark.asyncio
async def test_payout_ledger_reconciliation_exclusions_pending_tds_and_csv_parity(isolated_db):
    db = isolated_db
    tenant_id = "default"
    doc_pan_id = "doc-pan-valid"
    doc_nopan_id = "doc-no-pan"

    await db["clinic_settings"].insert_one({
        "tenant_id": tenant_id,
        "tan_number": "BLRC98765E",
        "commercial_terms": {"platform_commission_rate": 0.10},
    })

    # Doctor 1: Valid PAN, 10% clinic terms unless checkout split specifies otherwise
    await db["doctors"].insert_one({
        "id": doc_pan_id,
        "user_id": doc_pan_id,
        "tenant_id": tenant_id,
        "full_name": "Dr. Ananya Rao",
        "pan_number": "ABCDE1234F",
        "pan_verified": True,
        "approval_status": "approved",
        "approved_for_consultation": True,
        "active": True,
    })
    # Doctor 2: Missing PAN, 0% commission contract
    await db["doctors"].insert_one({
        "id": doc_nopan_id,
        "user_id": doc_nopan_id,
        "tenant_id": tenant_id,
        "full_name": "Dr. Vikram Mehta",
        "pan_number": None,
        "commission_rate": 0.0,
        "approval_status": "approved",
        "approved_for_consultation": True,
        "active": True,
    })

    # --- A. ELIGIBLE COMPLETED CONSULTATIONS (Doctor 1 in FY 2026-27) ---
    # Apt 1: Completed, ₹45,000 (below ₹50k threshold) with actual payout_reference & settled_at
    await db["appointments"].insert_one({
        "id": "apt-comp-1",
        "tenant_id": tenant_id,
        "doctor_id": doc_pan_id,
        "patient_id": "pat-1",
        "status": "completed",
        "completed_at": "2026-05-10T10:00:00+00:00",
    })
    await db["payments"].insert_one({
        "id": "pay-comp-1",
        "tenant_id": tenant_id,
        "doctor_id": doc_pan_id,
        "appointment_id": "apt-comp-1",
        "amount_paise": 5_000_000,  # ₹50,000 paid; 10% clinic commission = ₹5,000; doctor fee = ₹45,000
        "status": "captured",
        "verified_at": "2026-05-10T09:00:00+00:00",
    })
    await db["doctor_payout_ledger"].insert_one({
        "id": "led-comp-1",
        "tenant_id": tenant_id,
        "payment_id": "pay-comp-1",
        "appointment_id": "apt-comp-1",
        "doctor_id": doc_pan_id,
        "payout_reference": "UTR202605120001",
        "settled_at": "2026-05-12T14:30:00+00:00",
        "status": "settled",
    })

    # Apt 2: Completed, checkout fee split (₹10,000 doctor fee + ₹500 platform convenience fee = ₹10,500)
    # Cumulative doctor fee becomes ₹45,000 + ₹10,000 = ₹55,000 -> crosses ₹50k by ₹5,000 -> 10% TDS = ₹500
    # No payout_reference -> status MUST remain `settlement_ready`, NOT `settled`
    await db["appointments"].insert_one({
        "id": "apt-comp-2",
        "tenant_id": tenant_id,
        "doctor_id": doc_pan_id,
        "patient_id": "pat-2",
        "status": "completed",
        "completed_at": "2026-06-15T11:00:00+00:00",
    })
    await db["payments"].insert_one({
        "id": "pay-comp-2",
        "tenant_id": tenant_id,
        "doctor_id": doc_pan_id,
        "appointment_id": "apt-comp-2",
        "amount_paise": 1_050_000,
        "base_fee_paise": 1_000_000,
        "platform_fee_paise": 50_000,
        "status": "captured",
        "verified_at": "2026-06-15T10:00:00+00:00",
    })

    # --- B. ELIGIBLE COMPLETED CONSULTATION (Doctor 2, No PAN, 206AA 20% TDS) ---
    # ₹60,000 with 0% commission -> crosses ₹50k by ₹10,000 -> 20% 206AA TDS = ₹2,000; Net = ₹58,000
    await db["appointments"].insert_one({
        "id": "apt-comp-3",
        "tenant_id": tenant_id,
        "doctor_id": doc_nopan_id,
        "patient_id": "pat-3",
        "status": "completed",
        "completed_at": "2026-07-01T10:00:00+00:00",
    })
    await db["payments"].insert_one({
        "id": "pay-comp-3",
        "tenant_id": tenant_id,
        "doctor_id": doc_nopan_id,
        "appointment_id": "apt-comp-3",
        "amount_paise": 6_000_000,
        "status": "captured",
        "verified_at": "2026-07-01T09:00:00+00:00",
    })

    # --- C. PENDING CONSULTATION (Confirmed, verified payment, NOT completed yet) ---
    await db["appointments"].insert_one({
        "id": "apt-pending-1",
        "tenant_id": tenant_id,
        "doctor_id": doc_pan_id,
        "patient_id": "pat-4",
        "status": "confirmed",
        "starts_at": "2026-07-10T10:00:00+00:00",
    })
    await db["payments"].insert_one({
        "id": "pay-pending-1",
        "tenant_id": tenant_id,
        "doctor_id": doc_pan_id,
        "appointment_id": "apt-pending-1",
        "amount_paise": 55_000,  # ₹550 (₹500 + ₹50 split)
        "base_fee_paise": 50_000,
        "platform_fee_paise": 5_000,
        "status": "captured",
        "verified_at": "2026-07-05T09:00:00+00:00",
    })

    # --- D. EXCLUDED RECORDS (Must contribute ₹0 to doctor earnings!) ---
    # D1. Unlinked payment (like pay-0676ca74069e with no appointment_id)
    await db["payments"].insert_one({
        "id": "pay-0676ca74069e",
        "tenant_id": tenant_id,
        "amount_paise": 55_000,
        "status": "captured",
        "verified_at": "2026-06-20T09:00:00+00:00",
    })
    # D2. Orphaned payment (missing appointment doc)
    await db["payments"].insert_one({
        "id": "pay-orphaned-1",
        "tenant_id": tenant_id,
        "doctor_id": doc_pan_id,
        "appointment_id": "apt-does-not-exist",
        "amount_paise": 200_000,
        "status": "captured",
        "verified_at": "2026-06-21T09:00:00+00:00",
    })
    # D3. Duplicate capture on apt-comp-1
    await db["payments"].insert_one({
        "id": "pay-dup-1",
        "tenant_id": tenant_id,
        "doctor_id": doc_pan_id,
        "appointment_id": "apt-comp-1",
        "amount_paise": 5_000_000,
        "status": "captured",
        "verified_at": "2026-05-10T09:05:00+00:00",
    })
    # D4. Cancelled appointment with captured payment
    await db["appointments"].insert_one({
        "id": "apt-cancelled-1",
        "tenant_id": tenant_id,
        "doctor_id": doc_pan_id,
        "patient_id": "pat-5",
        "status": "cancelled",
        "starts_at": "2026-06-22T10:00:00+00:00",
    })
    await db["payments"].insert_one({
        "id": "pay-cancelled-1",
        "tenant_id": tenant_id,
        "doctor_id": doc_pan_id,
        "appointment_id": "apt-cancelled-1",
        "amount_paise": 100_000,
        "status": "captured",
        "verified_at": "2026-06-22T09:00:00+00:00",
    })
    # D5. Refunded payment
    await db["appointments"].insert_one({
        "id": "apt-refunded-1",
        "tenant_id": tenant_id,
        "doctor_id": doc_pan_id,
        "patient_id": "pat-6",
        "status": "cancelled",
        "starts_at": "2026-06-23T10:00:00+00:00",
    })
    await db["payments"].insert_one({
        "id": "pay-refunded-1",
        "tenant_id": tenant_id,
        "doctor_id": doc_pan_id,
        "appointment_id": "apt-refunded-1",
        "amount_paise": 150_000,
        "status": "refunded",
        "verified_at": "2026-06-23T09:00:00+00:00",
    })
    # D6. Orphaned `doctor_payout_ledger` document without verified payment
    await db["doctor_payout_ledger"].insert_one({
        "id": "led-orphaned-stub",
        "tenant_id": tenant_id,
        "doctor_id": doc_pan_id,
        "appointment_id": "apt-ghost",
        "payment_id": "pay-ghost",
        "gross_amount_paise": 999_900,
        "net_payable_paise": 750_000,
        "created_at": "2026-06-24T09:00:00+00:00",
    })

    # --- Test HTTP API endpoints (/admin/payout-ledger, /admin/payout-ledger/export, /doctor/payouts) ---
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.get(
            "/admin/payout-ledger?financial_year=2026-2027",
            headers={"X-Dev-Admin-Id": "admin-super", "X-Dev-Tenant-Id": tenant_id},
        )
        assert res.status_code == 200, res.text
        data = res.json()

        # Verify totals across ONLY the 3 eligible completed consultations:
        # Gross: ₹50,000 + ₹10,500 + ₹60,000 = ₹120,500
        # Commission: ₹5,000 + ₹500 + ₹0 = ₹5,500
        # Taxable (above ₹50k threshold): ₹0 + ₹5,000 + ₹10,000 = ₹15,000
        # TDS: ₹0 + ₹500 (10% 194J) + ₹2,000 (20% 206AA) = ₹2,500
        # Net: ₹45,000 (disbursed) + ₹9,500 (settlement_ready) + ₹58,000 (settlement_ready) = ₹112,500
        assert data["total_transactions"] == 3
        assert data["total_gross_inr"] == 120500.0
        assert data["total_platform_commission_inr"] == 5500.0
        assert data["total_taxable_amount_inr"] == 15000.0
        assert data["total_tds_withheld_inr"] == 2500.0
        assert data["total_net_payable_inr"] == 112500.0
        assert data["disbursed_net_inr"] == 45000.0
        assert data["settlement_ready_net_inr"] == 67500.0
        assert data["clinic_tan_valid"] is True

        # Pending consultation separated cleanly
        assert data["pending_consultations_count"] == 1
        assert data["pending_gross_inr"] == 550.0
        assert data["pending_platform_commission_inr"] == 50.0
        assert data["pending_net_estimated_inr"] == 500.0

        # All 6 excluded records tracked with ₹0 credited to earnings
        assert data["excluded_count"] == 6
        assert data["excluded_breakdown"]["unlinked_payment"] == 1
        assert data["excluded_breakdown"]["orphaned_payment"] == 1
        assert data["excluded_breakdown"]["duplicate_capture"] == 1
        assert data["excluded_breakdown"]["cancelled_or_unfulfilled"] == 1
        assert data["excluded_breakdown"]["refunded"] == 1
        assert data["excluded_breakdown"]["orphaned_ledger_entries"] == 1

        # Verify payout_reference & settled_at separation on entries
        by_pay = {e["payment_id"]: e for e in data["entries"]}
        assert by_pay["pay-comp-1"]["payout_status"] == "settled"
        assert by_pay["pay-comp-1"]["payout_reference"] == "UTR202605120001"
        assert by_pay["pay-comp-1"]["settled_at"] == "2026-05-12T14:30:00+00:00"
        assert by_pay["pay-comp-1"]["tax_deduction_status"] == "below_threshold"

        assert by_pay["pay-comp-2"]["payout_status"] == "settlement_ready"
        assert by_pay["pay-comp-2"]["payout_reference"] is None
        assert by_pay["pay-comp-2"]["tax_deduction_status"] == "deducted_194j"
        assert by_pay["pay-comp-2"]["tds_rate_percent"] == 10.0

        assert by_pay["pay-comp-3"]["payout_status"] == "settlement_ready"
        assert by_pay["pay-comp-3"]["tds_section"] == "206AA"
        assert by_pay["pay-comp-3"]["tax_deduction_status"] == "deducted_206aa_no_pan"
        assert by_pay["pay-comp-3"]["tds_rate_percent"] == 20.0

        # Verify CSV export matches backend JSON 1:1
        csv_res = await client.get(
            "/admin/payout-ledger/export?financial_year=2026-2027",
            headers={"X-Dev-Admin-Id": "admin-super", "X-Dev-Tenant-Id": tenant_id},
        )
        assert csv_res.status_code == 200
        assert "text/csv" in csv_res.headers["content-type"]
        csv_body = csv_res.text.lstrip("\ufeff")
        all_rows = list(csv.reader(io.StringIO(csv_body)))
        header_idx = next(i for i, r in enumerate(all_rows) if r and r[0] == "Ledger ID")
        summary_kv = {r[0]: r[1] for r in all_rows[1:header_idx] if len(r) >= 2}
        assert summary_kv["Verified Completed Consultations"] == "3"
        assert float(summary_kv["Total Gross Collected (INR)"]) == data["total_gross_inr"]
        assert float(summary_kv["Configured Platform Commission (INR)"]) == data["total_platform_commission_inr"]
        assert float(summary_kv["Total Taxable Amount (INR)"]) == data["total_taxable_amount_inr"]
        assert float(summary_kv["Total TDS Withheld (INR)"]) == data["total_tds_withheld_inr"]
        assert float(summary_kv["Settlement-Ready Net Payable (INR)"]) == data["settlement_ready_net_inr"]
        assert float(summary_kv["Disbursed Net Paid (INR)"]) == data["disbursed_net_inr"]
        assert float(summary_kv["Pending Consultation Net Estimate (INR)"]) == data["pending_net_estimated_inr"]
        assert int(summary_kv["Excluded Records Count"]) == data["excluded_count"]

        table_text = "\n".join([",".join(r) for r in all_rows[header_idx:] if r])
        rows = list(csv.DictReader(io.StringIO(table_text)))
        assert len(rows) == 3
        assert round(sum(float(r["Gross Collected (INR)"]) for r in rows), 2) == data["total_gross_inr"]
        assert round(sum(float(r["Platform Commission (INR)"]) for r in rows), 2) == data["total_platform_commission_inr"]
        assert round(sum(float(r["TDS Withheld (INR)"]) for r in rows), 2) == data["total_tds_withheld_inr"]
        assert round(sum(float(r["Net Payable (INR)"]) for r in rows), 2) == data["total_net_payable_inr"]
        csv_by_pay = {r["Payment ID"]: r for r in rows}
        assert csv_by_pay["pay-comp-1"]["Payout Reference"] == "UTR202605120001"
        assert csv_by_pay["pay-comp-1"]["Payout Status"] == "settled"
        assert csv_by_pay["pay-comp-2"]["Payout Status"] == "settlement_ready"
        assert csv_by_pay["pay-comp-3"]["TDS Section"] == "206AA"

        # Verify Doctor portal /doctor/payouts scoping (Doctor 1 only)
        doc_res = await client.get(
            "/doctor/payouts?financial_year=2026-2027",
            headers={"X-Dev-Doctor-Id": doc_pan_id, "X-Dev-Tenant-Id": tenant_id},
        )
        assert doc_res.status_code == 200, doc_res.text
        doc_data = doc_res.json()
        assert doc_data["total_transactions"] == 2
        assert doc_data["total_gross_inr"] == 60500.0
        assert doc_data["total_tds_withheld_inr"] == 500.0
        assert doc_data["total_net_payable_inr"] == 54500.0
        assert doc_data["disbursed_net_inr"] == 45000.0
        assert doc_data["settlement_ready_net_inr"] == 9500.0
        assert doc_data["pending_consultations_count"] == 1
        assert doc_data["pending_net_estimated_inr"] == 500.0

    # Verify idempotency + reversal sync helpers
    dup_attempt = await record_doctor_payout_ledger_entry(
        db,
        tenant_id,
        payment={"id": "pay-pending-2", "amount_paise": 55_000, "status": "captured"},
        appointment_id="apt-pending-1",
        doctor_id=doc_pan_id,
    )
    # First entry created for apt-pending-1
    assert dup_attempt is not None
    # Second capture for same appointment must be skipped
    dup_skipped = await record_doctor_payout_ledger_entry(
        db,
        tenant_id,
        payment={"id": "pay-pending-3-dup", "amount_paise": 55_000, "status": "captured"},
        appointment_id="apt-pending-1",
        doctor_id=doc_pan_id,
    )
    assert dup_skipped is None

    # Reversal marks stored ledger entry as reversed with 0 net payable
    await sync_payout_ledger_reversal(
        db,
        tenant_id,
        appointment_id="apt-pending-1",
        reason="Test cancellation reversal",
    )
    reversed_row = await db["doctor_payout_ledger"].find_one({"appointment_id": "apt-pending-1"})
    assert reversed_row["status"] == "reversed"
    assert reversed_row["net_payable_paise"] == 0
    assert reversed_row["tds_withheld_paise"] == 0
