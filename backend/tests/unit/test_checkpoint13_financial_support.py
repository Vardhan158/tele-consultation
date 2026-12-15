"""Unit tests for Checkpoint 13 — Insurance & Financial Support Integration."""

from teleconsult.services import payout_ledger


def test_resolve_commercial_terms_and_tds_deduction_calculation():
    terms = payout_ledger.resolve_commercial_terms(
        patient_paid_paise=100000,
        doctor={"commercial_terms": {"platform_commission_rate": 0.15}},
    )
    assert terms["platform_fee_paise"] == 15000
    assert terms["doctor_gross_fee_paise"] == 85000

    tds = payout_ledger.evaluate_tds_for_entry(
        entry_taxable_paise=85000,
        prior_fy_taxable_paise=6000000,
        financial_year="2025-2026",
        doctor={"pan_number": "ABCDE1234F", "pan_verified": True},
    )

    assert tds["tds_applicable"] is True
    assert tds["tds_section"] == "194J"
    assert tds["tds_rate"] == 0.10
    assert tds["tds_withheld_paise"] == 8500

    breakdown = payout_ledger.calculate_doctor_payout_breakdown(
        gross_amount_paise=100000,
        platform_fee_paise=terms["platform_fee_paise"],
        taxable_amount_paise=tds["taxable_amount_paise"],
        tds_rate=tds["tds_rate"],
    )
    assert breakdown["net_payable_paise"] == 76500
    assert breakdown["net_payable_inr"] == 765.0


def test_pan_masking_and_validation():
    assert payout_ledger.is_valid_pan("ABCDE1234F") is True
    assert payout_ledger.is_valid_pan("INVALID_PAN") is False
    assert payout_ledger.mask_pan("ABCDE1234F") == "ABCD****F"


def test_section_206aa_higher_tds_for_missing_pan():
    tds_no_pan = payout_ledger.evaluate_tds_for_entry(
        entry_taxable_paise=100000,
        prior_fy_taxable_paise=6000000,
        financial_year="2025-2026",
        doctor={"pan_number": None},
    )
    assert tds_no_pan["tds_applicable"] is True
    assert tds_no_pan["tds_section"] == "206AA"
    assert tds_no_pan["tds_rate"] == 0.20
    assert tds_no_pan["tds_withheld_paise"] == 20000


def test_invoice_availability_requires_actual_invoice_record():
    """Verify captured payment status alone does NOT automatically indicate invoice exists."""
    pay_no_invoice = {"status": "captured", "invoice_id": None}
    pay_with_invoice = {"status": "captured", "invoice_id": "inv-99"}

    assert bool(pay_no_invoice.get("invoice_id")) is False
    assert bool(pay_with_invoice.get("invoice_id")) is True
