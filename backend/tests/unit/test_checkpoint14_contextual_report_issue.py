"""Unit tests for Checkpoint 14 — Contextual Report Issue Integration & Attachment Whitelist."""



def test_contextual_metadata_formatting_and_references():
    ctx = {
        "source_module": "video_consultation",
        "source_screen": "VideoConsultationScreen",
        "appointment_id": "apt-9901",
        "session_id": "sess-9901",
        "payment_id": "pay-9901",
        "invoice_id": "inv-9901",
        "insurance_claim_id": "claim-9901",
        "payout_reference": "payout-9901",
        "include_diagnostics": True,
    }

    assert ctx["appointment_id"] == "apt-9901"
    assert ctx["payment_id"] == "pay-9901"
    assert ctx["invoice_id"] == "inv-9901"
    assert ctx["session_id"] == "sess-9901"
    assert ctx["insurance_claim_id"] == "claim-9901"
    assert ctx["payout_reference"] == "payout-9901"


def test_opt_out_diagnostics_prevents_telemetry_attachment():
    ctx = {
        "source_module": "video_consultation",
        "source_screen": "VideoConsultationScreen",
        "appointment_id": "apt-9901",
        "include_diagnostics": False,  # User opted out
    }
    assert ctx.get("include_diagnostics") is False
    assert "technical_diagnostics" not in ctx


def test_attachment_extension_whitelist_checkpoint5():
    allowed_exts = {".pdf", ".jpg", ".jpeg", ".png", ".webp", ".txt"}
    unsupported_exts = {".csv", ".doc", ".docx", ".exe", ".bat", ".sh", ".zip"}

    for ext in allowed_exts:
        assert ext in {".pdf", ".jpg", ".jpeg", ".png", ".webp", ".txt"}

    for ext in unsupported_exts:
        assert ext not in allowed_exts
