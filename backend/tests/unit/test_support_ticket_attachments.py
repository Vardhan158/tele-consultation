import hashlib
import importlib.util
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from teleconsult.kernel.authz.mongodb_policy import MongoPrincipal
from teleconsult.modules.admin import support_dashboard_routes as routes

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
PDF_BYTES = b"%PDF-1.7\n1 0 obj << /Type /Catalog >> endobj\n%%EOF\n"


@pytest.fixture(autouse=True)
def _tickets_in_department_scope(monkeypatch):
    """Department/assignment scoping is covered by Checkpoint 7 tests; tenant and clinic
    rejection paths below still run before this check."""
    monkeypatch.setattr(routes.rbac, "ticket_in_scope", AsyncMock(return_value=True))


def _principal(
    tenant_id: str = "tenant-1",
    clinic_id: str | None = "clinic-1",
) -> MongoPrincipal:
    return MongoPrincipal(
        user_id="support-agent-1",
        tenant_id=tenant_id,
        role="support",
        clinic_id=clinic_id,
    )


def _mock_database(ticket: dict | None = None, attachment: dict | None = None) -> dict:
    tickets = MagicMock()
    tickets.find_one = AsyncMock(return_value=ticket)
    tickets.update_one = AsyncMock(return_value=SimpleNamespace(matched_count=1))
    attachments = MagicMock()
    attachments.find_one = AsyncMock(return_value=attachment)
    attachments.insert_one = AsyncMock()
    attachments.update_one = AsyncMock(return_value=SimpleNamespace(matched_count=1))
    attachments.delete_one = AsyncMock()
    audit_logs = MagicMock()
    audit_logs.insert_one = AsyncMock()
    return {
        "support_tickets": tickets,
        "ticket_attachments": attachments,
        "audit_logs": audit_logs,
    }


def _ticket() -> dict:
    return {
        "id": "SUP-TEST-1",
        "tenant_id": "tenant-1",
        "clinic_id": "clinic-1",
        "attachments": [],
    }


def _upload_file(
    filename: str = "note.txt",
    content_type: str = "text/plain",
    content: bytes = b"Synthetic support attachment",
) -> SimpleNamespace:
    return SimpleNamespace(
        filename=filename,
        content_type=content_type,
        read=AsyncMock(return_value=content),
    )


def _audit_actions(db: dict) -> list[str]:
    return [call.args[0]["action"] for call in db["audit_logs"].insert_one.await_args_list]


def _reject(filename: str, content_type: str, content: bytes) -> str:
    with pytest.raises(routes.AttachmentValidationError) as error:
        routes._validate_ticket_attachment(filename, content_type, content)
    return error.value.reason


def test_scanner_dependency_is_removed() -> None:
    assert importlib.util.find_spec("teleconsult.adapters.malware_scan") is None
    assert not hasattr(routes, "scan_ticket_attachment")
    assert not hasattr(routes, "ClamAVScanner")


def test_allowlist_is_restricted_to_documents_and_images() -> None:
    assert set(routes.ATTACHMENT_TYPES_BY_EXTENSION) == {
        ".pdf", ".png", ".jpg", ".jpeg", ".webp", ".txt",
    }
    assert routes._validate_ticket_attachment("note.txt", "text/plain", b"Synthetic\n") == "text/plain"
    assert routes._validate_ticket_attachment("scan.png", "image/png", PNG_BYTES) == "image/png"
    assert routes._validate_ticket_attachment("report.pdf", "application/pdf", PDF_BYTES) == "application/pdf"
    for name, mime, body in [
        ("data.json", "application/json", b"{}"),
        ("data.csv", "text/csv", b"a,b\n"),
        ("app.log", "text/plain", b"log line"),
        ("anim.gif", "image/gif", b"GIF89a"),
        ("page.svg", "image/svg+xml", b"<svg/>"),
    ]:
        assert _reject(name, mime, body) in {"mime_extension_mismatch", "executable_file_rejected"}


def test_extension_mime_and_magic_bytes_must_match() -> None:
    assert _reject("note.txt", "application/pdf", b"%PDF-1.7") == "mime_extension_mismatch"
    assert _reject("image.png", "image/png", b"not a png") == "magic_bytes_mismatch"
    assert _reject("image.jpg", "image/jpeg", PNG_BYTES) == "magic_bytes_mismatch"
    assert _reject("report.pdf", "application/pdf", PNG_BYTES) == "magic_bytes_mismatch"
    assert _reject("run.txt", "text/plain", b"text\x00\x01binary") == "binary_text_content"
    assert _reject("latin.txt", "text/plain", b"\xff\xfe\xfa") == "invalid_text_encoding"
    assert _reject("empty.txt", "text/plain", b"") == "empty_file"


def test_executable_files_and_content_are_rejected() -> None:
    assert _reject("program.exe", "application/octet-stream", b"MZ") == "executable_file_rejected"
    assert _reject("invoice.exe.pdf", "application/pdf", PDF_BYTES) == "executable_file_rejected"
    assert _reject("page.html", "text/html", b"<script>") == "executable_file_rejected"
    assert _reject("payload.js.txt", "text/plain", b"alert(1)") == "executable_file_rejected"
    assert _reject("disguised.png", "image/png", b"MZ\x90\x00") == "executable_content_rejected"
    assert _reject("elf.txt", "text/plain", b"\x7fELF\x02") == "executable_content_rejected"
    assert _reject("script.txt", "text/plain", b"#!/bin/sh\nid\n") == "executable_content_rejected"
    assert _reject("archive.pdf", "application/pdf", b"PK\x03\x04zip") == "executable_content_rejected"


def test_pdf_active_content_is_rejected_including_hex_escaped_names() -> None:
    js_pdf = b"%PDF-1.7\n1 0 obj << /OpenAction << /S /JavaScript /JS (app.alert(1)) >> >>\n"
    escaped = b"%PDF-1.7\n1 0 obj << /S /J#61vaScript >>\n"
    launch = b"%PDF-1.4\n<< /S /Launch /F (cmd.exe) >>\n"
    for body in (js_pdf, escaped, launch):
        assert _reject("doc.pdf", "application/pdf", body) == "pdf_active_content_rejected"


def test_filename_sanitization() -> None:
    for bad in [
        "../note.txt", "a/b.txt", "a\\b.txt", "c:evil.txt", "note.txt:stream",
        "bad\nname.txt", "‮txt.exe", "photo‮gnp.txt", ".hidden.txt",
        "trailing.txt.", "", ".", "..", "x" * 256 + ".txt",
    ]:
        assert _reject(bad, "text/plain", b"synthetic") == "invalid_filename", bad
    assert routes._sanitize_attachment_filename("  Café receipt.txt ") == "Café receipt.txt"
    assert routes._resolve_private_attachment("validated/../../outside.txt", {"validated"}) is None
    assert routes._resolve_private_attachment("quarantine/x.upload", {"validated"}) is None


@pytest.mark.asyncio
async def test_upload_persists_validated_unscanned_metadata_without_scan_claims(
    monkeypatch,
    tmp_path,
) -> None:
    db = _mock_database(ticket=_ticket())
    monkeypatch.setattr(routes.mongo_database, "database", lambda: db)
    monkeypatch.setattr(routes, "PRIVATE_TICKET_ATTACHMENT_ROOT", tmp_path)

    result = await routes.upload_ticket_attachment("SUP-TEST-1", _upload_file(), _principal())

    document = db["ticket_attachments"].insert_one.await_args.args[0]
    stored_file = tmp_path / document["storage_key"]
    assert document["storage_key"].startswith("validated/")
    assert stored_file.read_bytes() == b"Synthetic support attachment"
    assert document["sha256"] == hashlib.sha256(b"Synthetic support attachment").hexdigest()
    assert document["status"] == "available"
    assert document["validation_status"] == "passed"
    assert document["scan_status"] == "not_scanned"
    assert "scan_engine" not in document and "scanned_at" not in document
    assert "data_b64" not in document
    assert result["scan_status"] == "not_scanned"
    assert "clean" not in str(document) and "clean" not in str(result)
    assert not list((tmp_path / "staging").glob("*"))
    actions = _audit_actions(db)
    assert actions == ["support_ticket.attachment_uploaded"]
    assert not any("scan" in action for action in actions)
    uploaded = db["audit_logs"].insert_one.await_args.args[0]["metadata"]
    assert uploaded["scan_status"] == "not_scanned"
    assert uploaded["sha256"] == document["sha256"]


@pytest.mark.asyncio
async def test_failed_metadata_persistence_removes_private_file_and_ticket_reference(
    monkeypatch,
    tmp_path,
) -> None:
    db = _mock_database(ticket=_ticket())
    db["ticket_attachments"].insert_one.side_effect = RuntimeError("synthetic database failure")
    monkeypatch.setattr(routes.mongo_database, "database", lambda: db)
    monkeypatch.setattr(routes, "PRIVATE_TICKET_ATTACHMENT_ROOT", tmp_path)

    with pytest.raises(RuntimeError, match="synthetic database failure"):
        await routes.upload_ticket_attachment("SUP-TEST-1", _upload_file(), _principal())

    assert not list((tmp_path / "validated").glob("*"))
    db["ticket_attachments"].delete_one.assert_awaited_once()
    ticket_update = db["support_tickets"].update_one.await_args.args[1]
    assert ticket_update["$pull"]["attachments"]["id"]


@pytest.mark.asyncio
async def test_ticket_update_conflict_rolls_back_metadata_and_private_file(
    monkeypatch,
    tmp_path,
) -> None:
    db = _mock_database(ticket=_ticket())
    db["support_tickets"].update_one = AsyncMock(
        side_effect=[
            SimpleNamespace(matched_count=0),
            SimpleNamespace(matched_count=1),
        ]
    )
    monkeypatch.setattr(routes.mongo_database, "database", lambda: db)
    monkeypatch.setattr(routes, "PRIVATE_TICKET_ATTACHMENT_ROOT", tmp_path)

    with pytest.raises(HTTPException) as error:
        await routes.upload_ticket_attachment("SUP-TEST-1", _upload_file(), _principal())

    assert error.value.status_code == 404
    db["ticket_attachments"].insert_one.assert_awaited_once()
    db["ticket_attachments"].delete_one.assert_awaited_once()
    assert db["support_tickets"].update_one.await_args_list[1].args[1]["$pull"]
    assert not list((tmp_path / "validated").glob("*"))


@pytest.mark.asyncio
async def test_oversized_upload_is_rejected_before_storage(monkeypatch, tmp_path) -> None:
    db = _mock_database(ticket=_ticket())
    monkeypatch.setattr(routes.mongo_database, "database", lambda: db)
    monkeypatch.setattr(routes, "PRIVATE_TICKET_ATTACHMENT_ROOT", tmp_path)

    upload = _upload_file(content=b"x" * (routes.MAX_ATTACHMENT_BYTES + 1))
    with pytest.raises(HTTPException) as error:
        await routes.upload_ticket_attachment("SUP-TEST-1", upload, _principal())

    assert error.value.status_code == 413
    db["ticket_attachments"].insert_one.assert_not_awaited()
    assert not list(tmp_path.iterdir())
    assert db["audit_logs"].insert_one.await_args.args[0]["metadata"]["reason"] == "size_limit_exceeded"


@pytest.mark.asyncio
async def test_invalid_upload_is_rejected_and_audited_without_storage(monkeypatch, tmp_path) -> None:
    db = _mock_database(ticket=_ticket())
    monkeypatch.setattr(routes.mongo_database, "database", lambda: db)
    monkeypatch.setattr(routes, "PRIVATE_TICKET_ATTACHMENT_ROOT", tmp_path)

    with pytest.raises(HTTPException) as error:
        await routes.upload_ticket_attachment(
            "SUP-TEST-1",
            _upload_file("tool.exe", "application/octet-stream", b"MZ\x90\x00"),
            _principal(),
        )

    assert error.value.status_code == 415
    db["ticket_attachments"].insert_one.assert_not_awaited()
    assert not list(tmp_path.iterdir())
    audit = db["audit_logs"].insert_one.await_args.args[0]
    assert audit["action"] == "support_ticket.attachment_rejected"
    assert audit["metadata"]["reason"] == "executable_file_rejected"


@pytest.mark.asyncio
async def test_cross_tenant_upload_is_rejected_before_file_storage(monkeypatch, tmp_path) -> None:
    db = _mock_database(ticket=None)
    monkeypatch.setattr(routes.mongo_database, "database", lambda: db)
    monkeypatch.setattr(routes, "PRIVATE_TICKET_ATTACHMENT_ROOT", tmp_path)

    with pytest.raises(HTTPException) as error:
        await routes.upload_ticket_attachment(
            "SUP-OTHER-TENANT",
            _upload_file(),
            _principal(tenant_id="tenant-1"),
        )

    assert error.value.status_code == 404
    db["ticket_attachments"].insert_one.assert_not_awaited()
    assert not list(tmp_path.iterdir())
    audit = db["audit_logs"].insert_one.await_args.args[0]
    assert audit["action"] == "support_ticket.attachment_access_denied"
    assert audit["metadata"]["reason"] == "ticket_not_accessible"


def _validated_attachment(tmp_path, content: bytes, filename: str = "note.txt") -> dict:
    attachment_id = "attachment-1"
    validated_dir = tmp_path / "validated"
    validated_dir.mkdir()
    (validated_dir / f"{attachment_id}.txt").write_bytes(content)
    return {
        "id": attachment_id,
        "tenant_id": "tenant-1",
        "ticket_id": "SUP-TEST-1",
        "filename": filename,
        "content_type": "text/plain",
        "status": "available",
        "validation_status": "passed",
        "scan_status": "not_scanned",
        "storage_key": f"validated/{attachment_id}.txt",
        "sha256": hashlib.sha256(content).hexdigest(),
    }


@pytest.mark.asyncio
async def test_download_validates_integrity_and_sets_safe_headers(monkeypatch, tmp_path) -> None:
    content = b"Synthetic attachment for download"
    attachment = _validated_attachment(tmp_path, content, filename="Café note.txt")
    db = _mock_database(ticket=_ticket(), attachment=attachment)
    monkeypatch.setattr(routes.mongo_database, "database", lambda: db)
    monkeypatch.setattr(routes, "PRIVATE_TICKET_ATTACHMENT_ROOT", tmp_path)

    response = await routes.download_ticket_attachment("SUP-TEST-1", "attachment-1", _principal())

    assert response.body == content
    headers = response.headers
    assert headers["content-type"] == "text/plain; charset=utf-8"
    assert headers["content-disposition"] == (
        "attachment; filename=\"Caf_ note.txt\"; filename*=UTF-8''Caf%C3%A9%20note.txt"
    )
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["content-security-policy"] == "default-src 'none'; sandbox; frame-ancestors 'none'"
    assert headers["cache-control"] == "private, no-store, max-age=0"
    assert headers["x-frame-options"] == "DENY"
    assert headers["x-download-options"] == "noopen"
    assert headers["cross-origin-resource-policy"] == "same-origin"
    audit = db["audit_logs"].insert_one.await_args.args[0]
    assert audit["action"] == "support_ticket.attachment_downloaded"
    assert audit["metadata"]["scan_status"] == "not_scanned"


@pytest.mark.asyncio
async def test_tampered_file_fails_integrity_check(monkeypatch, tmp_path) -> None:
    attachment = _validated_attachment(tmp_path, b"original")
    (tmp_path / "validated" / "attachment-1.txt").write_bytes(b"tampered")
    db = _mock_database(ticket=_ticket(), attachment=attachment)
    monkeypatch.setattr(routes.mongo_database, "database", lambda: db)
    monkeypatch.setattr(routes, "PRIVATE_TICKET_ATTACHMENT_ROOT", tmp_path)

    with pytest.raises(HTTPException) as error:
        await routes.download_ticket_attachment("SUP-TEST-1", "attachment-1", _principal())
    assert error.value.status_code == 404
    assert db["audit_logs"].insert_one.await_args.args[0]["metadata"]["reason"] == (
        "file_integrity_check_failed"
    )


@pytest.mark.asyncio
async def test_cross_clinic_download_is_rejected(monkeypatch, tmp_path) -> None:
    db = _mock_database(ticket=None)
    monkeypatch.setattr(routes.mongo_database, "database", lambda: db)
    monkeypatch.setattr(routes, "PRIVATE_TICKET_ATTACHMENT_ROOT", tmp_path)

    with pytest.raises(HTTPException) as error:
        await routes.download_ticket_attachment(
            "SUP-OTHER-CLINIC",
            "attachment-1",
            _principal(clinic_id="clinic-1"),
        )

    assert error.value.status_code == 404
    db["ticket_attachments"].find_one.assert_not_awaited()
    assert db["audit_logs"].insert_one.await_args.args[0]["metadata"]["reason"] == (
        "ticket_not_accessible"
    )


@pytest.mark.parametrize(
    "legacy",
    [
        {"data_b64": "c3ludGhldGlj"},
        {"scan_status": "pending", "storage_key": "quarantine/legacy.upload"},
        {"scan_status": "quarantined", "storage_key": "clean/legacy.txt"},
        {"scan_status": "clean", "storage_key": "clean/legacy.txt"},  # no genuine verdict
        {"scan_status": "not_scanned", "storage_key": "validated/legacy.txt"},  # no validation
        {"status": "deleted", "validation_status": "passed", "storage_key": "validated/x.txt"},
    ],
)
@pytest.mark.asyncio
async def test_legacy_or_unreleased_attachments_are_not_downloadable(
    monkeypatch,
    tmp_path,
    legacy,
) -> None:
    for directory in ("clean", "quarantine", "validated"):
        (tmp_path / directory).mkdir()
    for path in ("clean/legacy.txt", "quarantine/legacy.upload", "validated/legacy.txt", "validated/x.txt"):
        (tmp_path / path).write_bytes(b"synthetic legacy")
    attachment = {
        "id": "legacy-attachment",
        "tenant_id": "tenant-1",
        "ticket_id": "SUP-TEST-1",
        "content_type": "text/plain",
        "sha256": hashlib.sha256(b"synthetic legacy").hexdigest(),
        **legacy,
    }
    db = _mock_database(ticket=_ticket(), attachment=attachment)
    monkeypatch.setattr(routes.mongo_database, "database", lambda: db)
    monkeypatch.setattr(routes, "PRIVATE_TICKET_ATTACHMENT_ROOT", tmp_path)

    with pytest.raises(HTTPException) as error:
        await routes.download_ticket_attachment("SUP-TEST-1", "legacy-attachment", _principal())

    assert error.value.status_code == 410
    db["ticket_attachments"].update_one.assert_not_awaited()
    assert (tmp_path / "quarantine" / "legacy.upload").exists()
    assert db["audit_logs"].insert_one.await_args.args[0]["metadata"]["reason"] == (
        "attachment_not_released"
    )


@pytest.mark.asyncio
async def test_previously_genuinely_scanned_attachment_remains_downloadable(
    monkeypatch,
    tmp_path,
) -> None:
    content = b"previously scanned"
    (tmp_path / "clean").mkdir()
    (tmp_path / "clean" / "old.txt").write_bytes(content)
    attachment = {
        "id": "old",
        "tenant_id": "tenant-1",
        "ticket_id": "SUP-TEST-1",
        "filename": "old.txt",
        "content_type": "text/plain",
        "scan_status": "clean",
        "scan_engine": "ClamAV",
        "scanned_at": "2026-11-01T00:00:00+00:00",
        "storage_key": "clean/old.txt",
        "sha256": hashlib.sha256(content).hexdigest(),
    }
    db = _mock_database(ticket=_ticket(), attachment=attachment)
    monkeypatch.setattr(routes.mongo_database, "database", lambda: db)
    monkeypatch.setattr(routes, "PRIVATE_TICKET_ATTACHMENT_ROOT", tmp_path)

    response = await routes.download_ticket_attachment("SUP-TEST-1", "old", _principal())
    assert response.body == content


@pytest.mark.asyncio
async def test_delete_removes_private_file_and_records_audit(monkeypatch, tmp_path) -> None:
    attachment = _validated_attachment(tmp_path, b"Synthetic attachment")
    stored_file = tmp_path / "validated" / "attachment-1.txt"
    db = _mock_database(ticket=_ticket(), attachment=attachment)
    monkeypatch.setattr(routes.mongo_database, "database", lambda: db)
    monkeypatch.setattr(routes, "PRIVATE_TICKET_ATTACHMENT_ROOT", tmp_path)

    response = await routes.delete_ticket_attachment("SUP-TEST-1", "attachment-1", _principal())

    assert response.status_code == 204
    assert not stored_file.exists()
    update = db["ticket_attachments"].update_one.await_args.args
    assert update[0]["status"] == {"$ne": "deleted"}
    assert update[1]["$set"]["status"] == "deleted"
    assert "scan_status" not in update[1]["$set"]
    assert "data_b64" in update[1]["$unset"]
    assert db["audit_logs"].insert_one.await_args.args[0]["action"] == (
        "support_ticket.attachment_deleted"
    )
