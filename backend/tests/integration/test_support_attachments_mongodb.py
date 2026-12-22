"""Checkpoint 5: secure support-ticket attachments against the teleconsult_test database.

Uses only synthetic data. Malware scanning is not part of this flow: the test
asserts that attachments are recorded as ``not_scanned`` and never as clean.
"""

import asyncio
import hashlib
import json
import os
import secrets
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from teleconsult.config.settings import get_settings
from teleconsult.main import app
from teleconsult.modules.admin import support_dashboard_routes as routes
from teleconsult.modules.identity.auth_routes import token_hash
from tests.conftest import grant_support_access

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00" * 13
PDF_BYTES = b"%PDF-1.7\n1 0 obj << /Type /Catalog >> endobj\ntrailer << >>\n%%EOF\n"
EVIDENCE_PATH = os.getenv("CHECKPOINT5_EVIDENCE_PATH")


def _jsonable(value):
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items() if k != "_id"}
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.mongodb_integration
async def test_support_attachment_lifecycle_isolation_and_validation(
    mongodb_test_database,
    monkeypatch,
    tmp_path,
):
    db = mongodb_test_database
    settings = get_settings()
    assert settings.mongodb_database == "teleconsult_test"
    assert db.name == "teleconsult_test"
    monkeypatch.setattr(routes, "PRIVATE_TICKET_ATTACHMENT_ROOT", tmp_path)

    evidence: dict = {"database": db.name, "responses": {}, "mongodb": {}}
    tenant_id = str(settings.default_tenant_id)
    other_tenant_id = f"tenant-c5-{secrets.token_hex(4)}"
    clinic_id = f"clinic-c5-{secrets.token_hex(4)}"
    other_clinic_id = f"clinic-c5-other-{secrets.token_hex(4)}"
    now = datetime.now(UTC)
    suffix = secrets.token_hex(4)

    principals = {
        "support": ("support", tenant_id, None),
        "clinic_support": ("support", tenant_id, clinic_id),
        "other_clinic_support": ("support", tenant_id, other_clinic_id),
        "other_tenant_support": ("support", other_tenant_id, None),
        "patient": ("patient", tenant_id, None),
    }
    tokens: dict[str, str] = {}
    for key, (role, user_tenant, user_clinic) in principals.items():
        user_id = f"c5-{key}-{suffix}"
        tokens[key] = f"session-{secrets.token_hex(16)}"
        user = {
            "id": user_id,
            "tenant_id": user_tenant,
            "full_name": f"Synthetic {key}",
            "email": f"{user_id}@teleconsult.local",
            "role": role,
            "active": True,
            "verified_at": now,
            "must_change_password": False,
        }
        if user_clinic:
            user["clinic_id"] = user_clinic
        await db["users"].insert_one(user)
        await db["user_sessions"].insert_one({
            "id": f"sess-{user_id}",
            "tenant_id": user_tenant,
            "user_id": user_id,
            "token_hash": token_hash(tokens[key]),
            "expires_at": now + timedelta(hours=1),
        })

    # Checkpoint 7: these staff work unassigned tickets across departments (supervisor role).
    for key, (role, user_tenant, _user_clinic) in principals.items():
        if role == "support":
            await grant_support_access(db, user_tenant, f"c5-{key}-{suffix}")

    ticket_id = f"SUP-C5-{suffix}"
    clinic_ticket_id = f"SUP-C5-CLINIC-{suffix}"
    other_tenant_ticket_id = f"SUP-C5-OTHER-{suffix}"
    await db["support_tickets"].insert_many([
        {"id": ticket_id, "requester_id": f"c5-requester-{suffix}", "tenant_id": tenant_id, "subject": "Synthetic attachment ticket",
         "status": "OPEN", "priority": "MEDIUM", "attachments": [], "created_at": now},
        {"id": clinic_ticket_id, "requester_id": f"c5-requester-{suffix}", "tenant_id": tenant_id, "clinic_id": clinic_id,
         "subject": "Synthetic clinic ticket", "status": "OPEN", "attachments": [], "created_at": now},
        {"id": other_tenant_ticket_id, "requester_id": f"c5-requester-{suffix}", "tenant_id": other_tenant_id,
         "subject": "Synthetic other-tenant ticket", "status": "OPEN", "attachments": [], "created_at": now},
    ])

    # Legacy records written by earlier implementations: must stay unavailable.
    legacy_inline = {
        "id": f"legacy-inline-{suffix}", "tenant_id": tenant_id, "ticket_id": ticket_id,
        "filename": "legacy.txt", "content_type": "text/plain", "data_b64": "c3ludGhldGlj",
    }
    legacy_quarantined = {
        "id": f"legacy-quarantine-{suffix}", "tenant_id": tenant_id, "ticket_id": ticket_id,
        "filename": "legacy.pdf", "content_type": "application/pdf",
        "scan_status": "pending", "storage_key": f"quarantine/legacy-{suffix}.upload",
        "sha256": hashlib.sha256(PDF_BYTES).hexdigest(),
    }
    (tmp_path / "quarantine").mkdir()
    (tmp_path / "quarantine" / f"legacy-{suffix}.upload").write_bytes(PDF_BYTES)
    await db["ticket_attachments"].insert_many([dict(legacy_inline), dict(legacy_quarantined)])

    base = "/api/v1/support-dashboard/tickets"
    transport = ASGITransport(app=app)

    def client(key: str | None) -> AsyncClient:
        cookies = {"teleconsult_session": tokens[key]} if key else None
        return AsyncClient(transport=transport, base_url="https://test", cookies=cookies)

    async with (
        client("support") as support,
        client("clinic_support") as clinic_support,
        client("other_clinic_support") as other_clinic,
        client("other_tenant_support") as other_tenant,
        client("patient") as patient,
        client(None) as anonymous,
    ):
        patient_ticket = f"SUP-PAT-{suffix}"
        await db["support_tickets"].insert_one({
            "id": patient_ticket, "tenant_id": tenant_id, "status": "OPEN",
            "requester_id": f"c5-patient-{suffix}", "attachments": [], "created_at": now,
        })
        portal = "/api/v1/support-access/tickets"
        url = f"{portal}/{patient_ticket}/attachments"
        files = {"file": ("synthetic.txt", b"synthetic", "text/plain")}
        for denied in (ticket_id, other_tenant_ticket_id):
            assert (await patient.post(f"{portal}/{denied}/attachments", files=files)).status_code == 404
        result = await patient.post(url, files=files)
        assert result.status_code == 200, result.text
        item = result.json()
        path = f"{url}/{item['id']}"
        assert (await patient.get(path)).content == b"synthetic"
        staff_url = f"{base}/{patient_ticket}/attachments"
        assert (await support.get(f"{staff_url}/{item['id']}")).content == b"synthetic"
        internal = (await support.post(staff_url, files=files)).json()
        assert (await patient.delete(f"{url}/{internal['id']}")).status_code == 404
        assert (await patient.get(f"{url}/{internal['id']}")).status_code == 404
        async with client("patient") as refreshed:
            assert (await refreshed.get(url)).json() == [
                {"id": item["id"], "filename": "synthetic.txt", "size": 9}
            ]
            assert (await refreshed.delete(path)).status_code == 204
            assert (await refreshed.get(url)).json() == []
        assert (await support.delete(f"{staff_url}/{internal['id']}")).status_code == 204
        for name, body, mime in [
            ("image.jpg", b"\xff\xd8\xffsynthetic", "image/jpeg"),
            ("image.jpeg", b"\xff\xd8\xffsynthetic", "image/jpeg"),
            ("image.webp", b"RIFF0000WEBPsynthetic", "image/webp"),
            ("image.png", PNG_BYTES, "image/png"),
            ("report.pdf", PDF_BYTES, "application/pdf"),
            ("limit.txt", b"x" * (10 * 1024 * 1024), "text/plain"),
        ]:
            uploaded = await patient.post(url, files={"file": (name, body, mime)})
            assert uploaded.status_code == 200, uploaded.text
            assert (await patient.delete(f"{url}/{uploaded.json()['id']}")).status_code == 204
        oversized = ("large.txt", b"x" * (10 * 1024 * 1024 + 1), "text/plain")
        assert (await patient.post(url, files={"file": oversized})).status_code == 413
        rejected = await patient.post(url, files={"file": ("bad.zip", b"data", "application/zip")})
        assert rejected.status_code in (415, 422)
        actions = await db["audit_logs"].distinct("action", {
            "actor_id": f"c5-patient-{suffix}", "target_id": patient_ticket,
        })
        for action in ("uploaded", "downloaded", "deleted", "rejected", "access_denied"):
            assert f"support_ticket.attachment_{action}" in actions

        # 1. Successful uploads (text, PNG, PDF) ----------------------------------
        uploads = {}
        for name, mime, body in [
            ("Synthetic note.txt", "text/plain", b"Synthetic support note\n"),
            ("screenshot.png", "image/png", PNG_BYTES),
            ("report.pdf", "application/pdf", PDF_BYTES),
        ]:
            response = await support.post(f"{base}/{ticket_id}/attachments", files={"file": (name, body, mime)})
            assert response.status_code == 200, response.text
            payload = response.json()
            assert payload["scan_status"] == "not_scanned"
            assert payload["validation_status"] == "passed"
            uploads[name] = (payload, body)
        evidence["responses"]["upload_txt"] = {
            "status": 200, "body": uploads["Synthetic note.txt"][0],
        }

        txt_payload, txt_body = uploads["Synthetic note.txt"]
        stored = await db["ticket_attachments"].find_one({"tenant_id": tenant_id, "id": txt_payload["id"]})
        assert stored["ticket_id"] == ticket_id
        assert stored["status"] == "available"
        assert stored["validation_status"] == "passed"
        assert stored["scan_status"] == "not_scanned"
        assert "scan_engine" not in stored and "scanned_at" not in stored and "data_b64" not in stored
        assert stored["sha256"] == hashlib.sha256(txt_body).hexdigest()
        assert stored["storage_key"].startswith("validated/")
        assert (tmp_path / stored["storage_key"]).read_bytes() == txt_body
        evidence["mongodb"]["ticket_attachment_after_upload"] = _jsonable(stored)

        # 2. Authorized download --------------------------------------------------
        for payload, body in uploads.values():
            response = await support.get(f"{base}/{ticket_id}/attachments/{payload['id']}")
            assert response.status_code == 200
            assert response.content == body
            assert response.headers["content-disposition"].startswith("attachment;")
            assert response.headers["x-content-type-options"] == "nosniff"
            assert "sandbox" in response.headers["content-security-policy"]
            assert response.headers["cache-control"] == "private, no-store, max-age=0"
        download = await support.get(f"{base}/{ticket_id}/attachments/{txt_payload['id']}")
        evidence["responses"]["download_txt"] = {
            "status": download.status_code,
            "body": download.text,
            "headers": {k: v for k, v in download.headers.items() if k in {
                "content-type", "content-disposition", "x-content-type-options",
                "content-security-policy", "cache-control", "x-frame-options",
                "x-download-options", "cross-origin-resource-policy", "referrer-policy",
            }},
        }

        # 3. Concurrent uploads ---------------------------------------------------
        concurrent_count = 8
        responses = await asyncio.gather(*[
            support.post(
                f"{base}/{ticket_id}/attachments",
                files={"file": (f"concurrent-{i}.txt", f"Synthetic concurrent {i}\n".encode(), "text/plain")},
            )
            for i in range(concurrent_count)
        ])
        assert [r.status_code for r in responses] == [200] * concurrent_count
        concurrent_ids = {r.json()["id"] for r in responses}
        assert len(concurrent_ids) == concurrent_count
        ticket_doc = await db["support_tickets"].find_one({"tenant_id": tenant_id, "id": ticket_id})
        summary_ids = [a["id"] for a in ticket_doc["attachments"]]
        assert concurrent_ids <= set(summary_ids)
        assert len(summary_ids) == len(set(summary_ids)) == 3 + concurrent_count
        persisted = await db["ticket_attachments"].count_documents(
            {"tenant_id": tenant_id, "id": {"$in": list(concurrent_ids)}, "status": "available"}
        )
        assert persisted == concurrent_count
        assert len(list((tmp_path / "validated").iterdir())) == 3 + concurrent_count
        evidence["responses"]["concurrent_uploads"] = [r.status_code for r in responses]
        evidence["mongodb"]["ticket_summary_count_after_concurrency"] = len(summary_ids)

        # 4. Unauthorized access prevention --------------------------------------
        att_url = f"{base}/{ticket_id}/attachments/{txt_payload['id']}"
        denied = {
            "anonymous_download": (await anonymous.get(att_url)).status_code,
            "anonymous_upload": (await anonymous.post(f"{base}/{ticket_id}/attachments",
                                 files={"file": ("x.txt", b"x", "text/plain")})).status_code,
            "patient_download": (await patient.get(att_url)).status_code,
            "other_tenant_download": (await other_tenant.get(att_url)).status_code,
            "other_tenant_delete": (await other_tenant.delete(att_url)).status_code,
            "clinic_scoped_download_unscoped_ticket": (await clinic_support.get(att_url)).status_code,
            "other_tenant_upload": (await other_tenant.post(f"{base}/{ticket_id}/attachments",
                                    files={"file": ("x.txt", b"x", "text/plain")})).status_code,
            "unknown_attachment": (await support.get(f"{base}/{ticket_id}/attachments/does-not-exist")).status_code,
            "attachment_via_wrong_ticket": (await support.get(
                f"{base}/{other_tenant_ticket_id}/attachments/{txt_payload['id']}")).status_code,
        }
        assert denied == {
            "anonymous_download": 401,
            "anonymous_upload": 401,
            "patient_download": 403,
            "other_tenant_download": 404,
            "other_tenant_delete": 404,
            "clinic_scoped_download_unscoped_ticket": 404,
            "other_tenant_upload": 404,
            "unknown_attachment": 404,
            "attachment_via_wrong_ticket": 404,
        }
        clinic_upload = await clinic_support.post(
            f"{base}/{clinic_ticket_id}/attachments",
            files={"file": ("clinic.txt", b"Synthetic clinic note", "text/plain")},
        )
        assert clinic_upload.status_code == 200
        clinic_att_url = f"{base}/{clinic_ticket_id}/attachments/{clinic_upload.json()['id']}"
        denied["other_clinic_download"] = (await other_clinic.get(clinic_att_url)).status_code
        denied["other_clinic_upload"] = (await other_clinic.post(
            f"{base}/{clinic_ticket_id}/attachments",
            files={"file": ("x.txt", b"x", "text/plain")})).status_code
        assert denied["other_clinic_download"] == 404
        assert denied["other_clinic_upload"] == 404
        assert (await clinic_support.get(clinic_att_url)).status_code == 200
        clinic_doc = await db["ticket_attachments"].find_one({"id": clinic_upload.json()["id"]})
        assert clinic_doc["clinic_id"] == clinic_id
        evidence["responses"]["unauthorized_access"] = denied

        # 5. Invalid file rejection ----------------------------------------------
        before = await db["ticket_attachments"].count_documents({"tenant_id": tenant_id, "ticket_id": ticket_id})
        files_before = len(list((tmp_path / "validated").iterdir()))
        invalid_cases = {
            "exe_extension": ("setup.exe", b"MZ\x90\x00synthetic", "application/octet-stream"),
            "double_extension": ("invoice.exe.pdf", PDF_BYTES, "application/pdf"),
            "pe_header_as_png": ("photo.png", b"MZ\x90\x00synthetic", "image/png"),
            "magic_mismatch": ("photo.png", b"GIF89a-synthetic", "image/png"),
            "mime_mismatch": ("note.txt", b"Synthetic", "application/pdf"),
            "disallowed_json": ("data.json", b"{}", "application/json"),
            "svg_active_content": ("image.svg", b"<svg onload='x'/>", "image/svg+xml"),
            "html": ("page.html", b"<script>synthetic</script>", "text/html"),
            "pdf_javascript": ("doc.pdf", b"%PDF-1.7\n<< /S /JavaScript /JS (synthetic) >>\n", "application/pdf"),
            "shell_script_txt": ("run.txt", b"#!/bin/sh\necho synthetic\n", "text/plain"),
            "binary_in_text": ("bin.txt", b"syn\x00\x01thetic", "text/plain"),
            "path_traversal_name": ("../../etc/passwd.txt", b"synthetic", "text/plain"),
            "rtlo_filename": ("invoice‮fdp.txt", b"synthetic", "text/plain"),
            "empty": ("empty.txt", b"", "text/plain"),
            "oversized": ("big.txt", b"a" * (10 * 1024 * 1024 + 1), "text/plain"),
        }
        invalid_results = {}
        for case, (name, body, mime) in invalid_cases.items():
            response = await support.post(f"{base}/{ticket_id}/attachments", files={"file": (name, body, mime)})
            invalid_results[case] = {"status": response.status_code, "detail": response.json().get("detail")}
        assert {k: v["status"] for k, v in invalid_results.items()} == {
            "exe_extension": 415,
            "double_extension": 415,
            "pe_header_as_png": 422,
            "magic_mismatch": 422,
            "mime_mismatch": 415,
            "disallowed_json": 415,
            "svg_active_content": 415,
            "html": 415,
            "pdf_javascript": 422,
            "shell_script_txt": 422,
            "binary_in_text": 422,
            "path_traversal_name": 400,
            "rtlo_filename": 400,
            "empty": 422,
            "oversized": 413,
        }
        assert await db["ticket_attachments"].count_documents({"tenant_id": tenant_id, "ticket_id": ticket_id}) == before
        assert len(list((tmp_path / "validated").iterdir())) == files_before
        assert not list((tmp_path / "staging").iterdir())
        evidence["responses"]["invalid_uploads"] = invalid_results

        # 6. Legacy attachments remain unavailable -------------------------------
        for legacy in (legacy_inline, legacy_quarantined):
            response = await support.get(f"{base}/{ticket_id}/attachments/{legacy['id']}")
            assert response.status_code == 410
            evidence["responses"][f"legacy_{legacy['id'].split('-')[1]}"] = {
                "status": response.status_code, "body": response.json(),
            }
            after = await db["ticket_attachments"].find_one({"tenant_id": tenant_id, "id": legacy["id"]})
            assert {k: v for k, v in after.items() if k != "_id"} == legacy
        assert (tmp_path / "quarantine" / f"legacy-{suffix}.upload").read_bytes() == PDF_BYTES

        # 7. Deletion -------------------------------------------------------------
        delete = await support.delete(att_url)
        assert delete.status_code == 204
        deleted_doc = await db["ticket_attachments"].find_one({"tenant_id": tenant_id, "id": txt_payload["id"]})
        assert deleted_doc["status"] == "deleted"
        assert deleted_doc["deleted_by"] == f"c5-support-{suffix}"
        assert deleted_doc["scan_status"] == "not_scanned"
        assert not (tmp_path / stored["storage_key"]).exists()
        ticket_doc = await db["support_tickets"].find_one({"tenant_id": tenant_id, "id": ticket_id})
        assert txt_payload["id"] not in [a["id"] for a in ticket_doc["attachments"]]
        after_delete = {
            "delete": delete.status_code,
            "download_after_delete": (await support.get(att_url)).status_code,
            "delete_again": (await support.delete(att_url)).status_code,
        }
        assert after_delete == {"delete": 204, "download_after_delete": 410, "delete_again": 404}
        evidence["responses"]["deletion"] = after_delete
        evidence["mongodb"]["ticket_attachment_after_delete"] = _jsonable(deleted_doc)

    # 8. Audit log evidence -------------------------------------------------------
    audit = [a async for a in db["audit_logs"].find(
        {"target_id": {"$in": [ticket_id, clinic_ticket_id, other_tenant_ticket_id]},
         "action": {"$regex": "^support_ticket\\.attachment_"}},
    )]
    counts: dict[str, int] = {}
    for event in audit:
        counts[event["action"]] = counts.get(event["action"], 0) + 1
    assert counts["support_ticket.attachment_uploaded"] == 3 + concurrent_count + 1
    assert counts["support_ticket.attachment_downloaded"] >= 4
    assert counts["support_ticket.attachment_deleted"] == 1
    assert counts["support_ticket.attachment_rejected"] == len(invalid_cases)
    assert counts["support_ticket.attachment_access_denied"] >= 9
    assert not any("scan" in action for action in counts)
    for event in audit:
        if event["action"] == "support_ticket.attachment_uploaded":
            assert event["metadata"]["scan_status"] == "not_scanned"
        assert "clean" not in json.dumps(_jsonable(event["metadata"]))
    rejected_reasons = sorted({
        e["metadata"]["reason"] for e in audit if e["action"] == "support_ticket.attachment_rejected"
    })
    evidence["mongodb"]["audit_action_counts"] = counts
    evidence["mongodb"]["audit_rejection_reasons"] = rejected_reasons
    evidence["mongodb"]["audit_sample_uploaded"] = _jsonable(next(
        e for e in audit if e["action"] == "support_ticket.attachment_uploaded"
        and e["metadata"]["attachment_id"] == txt_payload["id"]
    ))

    if EVIDENCE_PATH:
        with open(EVIDENCE_PATH, "w", encoding="utf-8") as handle:
            json.dump(evidence, handle, indent=2, default=str)
