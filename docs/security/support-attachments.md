# Support ticket attachments: security controls

Endpoints (support portal, `support` / `clinic_admin` / `admin` roles only):

- `POST   /api/v1/support-dashboard/tickets/{ticket_id}/attachments`
- `GET    /api/v1/support-dashboard/tickets/{ticket_id}/attachments/{attachment_id}`
- `DELETE /api/v1/support-dashboard/tickets/{ticket_id}/attachments/{attachment_id}`

## Malware scanning status

**Attachments are not scanned for malware.** The application has no antivirus
dependency. Every attachment is stored with `scan_status: "not_scanned"`, and
no API response, database field or audit event describes a file as
malware-free, clean or virus-checked. Users who download an attachment should
treat it as untrusted content.

The controls below reduce risk but are **not** a substitute for malware
scanning.

## Controls in place

| Control | Behaviour |
|---|---|
| Size limit | At most 10 MB; larger uploads are rejected with `413`. Empty files are rejected. |
| Allowed formats | `.pdf` (`application/pdf`), `.png` (`image/png`), `.jpg`/`.jpeg` (`image/jpeg`), `.webp` (`image/webp`), `.txt` (`text/plain`). Everything else is rejected with `415`. |
| Extension and MIME match | The declared MIME type must match the extension. |
| Executable rejection | Executable or script extensions anywhere in the name (for example `invoice.exe.pdf`) are rejected. So is content starting with an executable, script or container signature (PE/`MZ`, ELF, Mach-O, `#!`, ZIP, OLE, DEX). |
| Magic bytes | PDF, PNG, JPEG and WEBP content must start with the correct file signature. |
| Content structure | Text must be UTF-8 with no binary control characters. PDFs with uncompressed `/JavaScript`, `/JS`, `/Launch`, `/EmbeddedFile(s)`, `/RichMedia` or `/XFA` names are rejected. This check is best-effort: it does not inspect compressed object streams. |
| Filename sanitisation | Names are NFC-normalised. Path separators, reserved characters (`\ / : * ? " < > \|`), control and format characters (including right-to-left override), leading dots and trailing dots or spaces are rejected. The stored file name on disk is always a random UUID. |
| Private storage | Files are written to a staging file, fsynced, then atomically moved into `backend/private_storage/support_ticket_attachments/validated/`. This directory is outside any static web root. MongoDB stores metadata and a SHA-256 hash only, never file bytes. |
| Tenant and clinic isolation | Every operation first loads the ticket scoped to the caller's tenant (and clinic, for clinic-scoped staff). Inaccessible tickets return `404`. |
| Safe downloads | Downloads verify the SHA-256 before serving. They are always sent as `Content-Disposition: attachment` with `X-Content-Type-Options: nosniff`, `Content-Security-Policy: default-src 'none'; sandbox`, `X-Frame-Options: DENY`, `Cache-Control: private, no-store`, `X-Download-Options: noopen` and `Cross-Origin-Resource-Policy: same-origin`. Nothing is rendered inline. |
| Deletion | Deletion is soft in MongoDB (`status: "deleted"`, `deleted_at`, `deleted_by`). The private file is removed, the ticket summary entry is pulled, and a deleted attachment can no longer be downloaded or deleted again. |
| Audit log | `audit_logs` records `support_ticket.attachment_uploaded` (with the SHA-256, validation checks and `scan_status: not_scanned`), `attachment_rejected` (with a reason code), `attachment_access_denied`, `attachment_downloaded`, `attachment_deleted` and `attachment_deletion_failed`. Events never contain file content. |

## Legacy attachments

Older records stay **unavailable**. This covers inline `data_b64` records, and
quarantined or otherwise unscanned files from earlier implementations.
Downloads of these records return `410` and are audited as
`attachment_access_denied` / `attachment_not_released`. No code path promotes
them automatically; affected users should re-upload the file.

The only earlier records that remain downloadable are those that hold a genuine
`scan_status: "clean"` verdict, with `scan_engine` and `scanned_at`, from a
scanner that actually ran. Any release or cleanup of legacy data requires
explicit operator approval and a separately reviewed procedure.

## Future enhancement: malware scanning

Malware scanning is planned as a future security enhancement. Any future
integration must:

1. Fail closed: if a scan errors or times out, the file is not released.
2. Record only verdicts the scanner actually returned. Never infer a clean
   status from validation or metadata.
3. Keep attachment bytes inside the deployment boundary unless a reviewed
   subprocessor agreement exists. Update `docs/compliance/subprocessors.md`.
4. Use only vendor-provided harmless test fixtures, such as EICAR, in tests.
5. Rescan legacy attachments under an operator-approved, audited migration
   before releasing them.
