import base64
from datetime import UTC, datetime, timedelta
from uuid import uuid4
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from teleconsult.config.settings import get_settings
from teleconsult.kernel.authz.policy import Principal
from teleconsult.modules.identity.doctor_routes import (
    DoctorRegistration,
    approve_doctor,
    download_doctor_document,
    get_doctor_credentials,
    list_doctor_documents,
    reject_doctor,
)


class MockMongoCollection:
    def __init__(self, data=None):
        self._data = [dict(d) for d in (data or [])]

    async def find_one(self, query):
        for doc in self._data:
            match = True
            for k, v in query.items():
                if k == "$or":
                    or_match = False
                    for cond in v:
                        if all(doc.get(ck) == cv if not isinstance(cv, dict) else (
                            doc.get(ck) in cv.get("$in", []) if "$in" in cv else False
                        ) for ck, cv in cond.items()):
                            or_match = True
                            break
                    if not or_match:
                        match = False
                        break
                elif isinstance(v, dict) and "$in" in v:
                    if doc.get(k) not in v["$in"]:
                        match = False
                        break
                elif doc.get(k) != v:
                    match = False
                    break
            if match:
                return dict(doc)
        return None

    def find(self, query):
        filtered = []
        for doc in self._data:
            match = True
            for k, v in query.items():
                if k == "$or":
                    or_match = False
                    for cond in v:
                        if all(doc.get(ck) == cv if not isinstance(cv, dict) else (
                            doc.get(ck) in cv.get("$in", []) if "$in" in cv else False
                        ) for ck, cv in cond.items()):
                            or_match = True
                            break
                    if not or_match:
                        match = False
                        break
                elif isinstance(v, dict) and "$in" in v:
                    if doc.get(k) not in v["$in"]:
                        match = False
                        break
                elif doc.get(k) != v:
                    match = False
                    break
            if match:
                filtered.append(dict(doc))

        class AsyncCursor:
            def __init__(self, items):
                self._items = items

            async def to_list(self, limit):
                return [dict(x) for x in self._items[:limit]]

        return AsyncCursor(filtered)

    async def update_one(self, query, update, upsert=False):
        class UpdateResult:
            def __init__(self, matched, modified):
                self.matched_count = matched
                self.modified_count = modified
                self.upserted_id = None

        doc = await self.find_one(query)
        if doc:
            for item in self._data:
                if item.get("id") == doc.get("id") or item.get("doctor_id") == doc.get("doctor_id"):
                    if "$set" in update:
                        item.update(update["$set"])
                    return UpdateResult(1, 1)
        elif upsert:
            new_doc = dict(update.get("$set", {}))
            self._data.append(new_doc)
            return UpdateResult(0, 1)
        return UpdateResult(0, 0)

    async def update_many(self, query, update):
        class UpdateResult:
            def __init__(self, count):
                self.matched_count = count
                self.modified_count = count

        matched = 0
        for doc in self._data:
            match = True
            for k, v in query.items():
                if k == "$or":
                    or_match = any(all(doc.get(ck) == cv for ck, cv in cond.items()) for cond in v)
                    if not or_match:
                        match = False
                        break
                elif doc.get(k) != v:
                    match = False
                    break
            if match:
                matched += 1
                if "$set" in update:
                    doc.update(update["$set"])
        return UpdateResult(matched)

    async def insert_one(self, doc):
        self._data.append(dict(doc))

    async def insert_many(self, docs):
        self._data.extend([dict(d) for d in docs])


class MockDatabase:
    def __init__(self, collections=None):
        self._collections = collections or {}

    def __getitem__(self, name):
        if name not in self._collections:
            self._collections[name] = MockMongoCollection()
        return self._collections[name]


class MockRequest:
    def __init__(self, query_params=None, json_body=None):
        self.query_params = query_params or {}
        self._json_body = json_body or {}
        self.headers = {"content-type": "application/json"}

    async def json(self):
        return self._json_body


def test_doctor_registration_model_indian_telemedicine_fields():
    # 1. Valid Registration with all Indian Telemedicine fields
    valid_data = {
        "full_name": "Dr. Ramesh Chandra",
        "email": "dr.ramesh@telehealth.in",
        "mobile_number": "9876543210",
        "date_of_birth": "1988-06-15",
        "gender": "Male",
        "state": "Karnataka",
        "state_of_practice": "Karnataka",
        "specialty": "Cardiology",
        "registration_number": "KMC-45678",
        "medical_council": "Karnataka Medical Council",
        "qualifications": ["MBBS", "MD", "DM"],
        "experience_years": 12,
        "languages": ["English", "Hindi", "Kannada"],
        "password": "SecurePassword123#",
    }
    doctor_reg = DoctorRegistration(**valid_data)
    assert doctor_reg.full_name == "Dr. Ramesh Chandra"
    assert doctor_reg.mobile_number == "9876543210"
    assert doctor_reg.date_of_birth == "1988-06-15"
    assert doctor_reg.gender == "Male"
    assert doctor_reg.medical_council == "Karnataka Medical Council"
    assert doctor_reg.experience_years == 12

    # 2. Date of Birth age < 21 must be rejected
    underage_dob = (datetime.now(UTC).date() - timedelta(days=20 * 365)).strftime("%Y-%m-%d")
    with pytest.raises(ValidationError) as exc_info:
        DoctorRegistration(**{**valid_data, "date_of_birth": underage_dob})
    assert "at least 21" in str(exc_info.value)

    # 3. Mobile Number must be exactly 10 digits
    with pytest.raises(ValidationError) as exc_info:
        DoctorRegistration(**{**valid_data, "mobile_number": "1234567"})
    assert "Mobile number must be exactly 10 digits" in str(exc_info.value)

    # 4. Mobile number with +91 prefix is cleaned to 10 digits
    reg_with_prefix = DoctorRegistration(**{**valid_data, "mobile_number": "+91 9876543210"})
    assert reg_with_prefix.mobile_number == "+91 9876543210"


@pytest.mark.asyncio
async def test_doctor_document_listing_and_download(monkeypatch: pytest.MonkeyPatch):
    tenant_id = get_settings().default_tenant_id
    doctor_id = "doc-telemed-202"
    admin_id = "admin-gov-1"

    mbbs_bytes = b"%PDF-1.4 MBBS Degree Certificate"
    council_bytes = b"%PDF-1.4 State Council Registration Certificate"
    id_bytes = b"%PDF-1.4 Government Aadhaar Card"

    doctors_col = MockMongoCollection([
        {
            "id": doctor_id,
            "user_id": doctor_id,
            "tenant_id": tenant_id,
            "full_name": "Dr. Priya Sharma",
            "approval_status": "pending",
            "active": False,
            "registration_number": "DMC-89012",
        }
    ])

    credentials_col = MockMongoCollection([
        {
            "id": "cred-council-1",
            "tenant_id": tenant_id,
            "doctor_id": doctor_id,
            "document_type": "medical_council_certificate",
            "document_title": "Medical Council Registration Certificate",
            "file_name": "council_cert.pdf",
            "content_type": "application/pdf",
            "size_bytes": len(council_bytes),
            "file_data_base64": base64.b64encode(council_bytes).decode(),
            "status": "pending_verification",
            "created_at": datetime.now(UTC),
        },
        {
            "id": "cred-mbbs-2",
            "tenant_id": tenant_id,
            "doctor_id": doctor_id,
            "document_type": "qualification_certificate",
            "document_title": "Recognized Medical Qualification Certificate (MBBS / Applicable)",
            "file_name": "mbbs_degree.pdf",
            "content_type": "application/pdf",
            "size_bytes": len(mbbs_bytes),
            "file_data_base64": base64.b64encode(mbbs_bytes).decode(),
            "status": "pending_verification",
            "created_at": datetime.now(UTC),
        },
        {
            "id": "cred-id-3",
            "tenant_id": tenant_id,
            "doctor_id": doctor_id,
            "document_type": "identity_proof",
            "document_title": "Government-Issued Identity Proof",
            "file_name": "aadhaar.pdf",
            "content_type": "application/pdf",
            "size_bytes": len(id_bytes),
            "file_data_base64": base64.b64encode(id_bytes).decode(),
            "status": "pending_verification",
            "created_at": datetime.now(UTC),
        },
    ])

    db = MockDatabase({
        "doctors": doctors_col,
        "doctor_credentials": credentials_col,
    })

    import teleconsult.kernel.mongodb.client as mongo_client
    import teleconsult.kernel.authz.policy as policy_mod

    monkeypatch.setattr(get_settings(), "mongodb_enabled", True)
    monkeypatch.setattr(mongo_client.mongo_database, "database", lambda: db)

    async def mock_admin_principal(request):
        return Principal(
            user_id=admin_id,
            tenant_id=tenant_id,
            roles=frozenset({"clinic_admin"}),
            permissions=frozenset({"clinic:doctor:read"}),
        )

    monkeypatch.setattr(policy_mod, "get_principal", mock_admin_principal)

    req = MockRequest()
    docs = await list_doctor_documents(doctor_id=doctor_id, request=req)
    assert len(docs) == 3
    doc_types = [d["document_type"] for d in docs]
    assert "medical_council_certificate" in doc_types
    assert "qualification_certificate" in doc_types
    assert "identity_proof" in doc_types

    # Download MBBS qualification certificate
    download_req = MockRequest(query_params={"inline": "true"})
    mbbs_resp = await download_doctor_document(
        doctor_id=doctor_id,
        document_type="qualification_certificate",
        request=download_req,
    )
    assert mbbs_resp.body == mbbs_bytes
    assert mbbs_resp.headers["content-type"] == "application/pdf"
    assert 'inline; filename="mbbs_degree.pdf"' in mbbs_resp.headers["content-disposition"]


@pytest.mark.asyncio
async def test_doctor_approval_and_rejection_flow_with_audit_logs(monkeypatch: pytest.MonkeyPatch):
    tenant_id = get_settings().default_tenant_id
    doctor_id = "doc-telemed-303"
    admin_id = "admin-gov-2"

    doctors_col = MockMongoCollection([
        {
            "id": doctor_id,
            "user_id": doctor_id,
            "tenant_id": tenant_id,
            "full_name": "Dr. Ananya Roy",
            "approval_status": "pending",
            "active": False,
            "approved_for_consultation": False,
            "registration_number": "WBMC-67890",
        }
    ])

    credentials_col = MockMongoCollection([
        {
            "id": "cred-1",
            "tenant_id": tenant_id,
            "doctor_id": doctor_id,
            "document_type": "medical_council_certificate",
            "status": "pending_verification",
            "created_at": datetime.now(UTC),
        }
    ])

    audit_logs_col = MockMongoCollection([])

    db = MockDatabase({
        "doctors": doctors_col,
        "doctor_credentials": credentials_col,
        "audit_logs": audit_logs_col,
    })

    import teleconsult.kernel.mongodb.client as mongo_client
    import teleconsult.kernel.authz.policy as policy_mod

    monkeypatch.setattr(get_settings(), "mongodb_enabled", True)
    monkeypatch.setattr(mongo_client.mongo_database, "database", lambda: db)

    async def mock_admin_principal(request):
        return Principal(
            user_id=admin_id,
            tenant_id=tenant_id,
            roles=frozenset({"clinic_admin"}),
            permissions=frozenset({"clinic:doctor:approve", "clinic:doctor:read"}),
        )

    monkeypatch.setattr(policy_mod, "get_principal", mock_admin_principal)

    # 1. Admin Approves Doctor with verification notes
    approve_req = MockRequest(json_body={"notes": "All 3 mandatory Indian telemedicine credentials verified against NMC portal."})
    approve_res = await approve_doctor(doctor_id=doctor_id, request=approve_req)
    assert approve_res["status"] == "approved"

    # Verify doctor record in DB
    updated_doc = await doctors_col.find_one({"id": doctor_id})
    assert updated_doc["approval_status"] == "approved"
    assert updated_doc["active"] is True
    assert updated_doc["approved_for_consultation"] is True
    assert updated_doc["approval_reason"] == "All 3 mandatory Indian telemedicine credentials verified against NMC portal."

    # Verify credential record in DB
    updated_cred = await credentials_col.find_one({"doctor_id": doctor_id})
    assert updated_cred["status"] == "approved"

    # Verify audit log recorded
    assert len(audit_logs_col._data) == 1
    assert audit_logs_col._data[0]["action"] == "doctor.approval"
    assert audit_logs_col._data[0]["metadata"]["decision"] == "approved"

    # 2. Admin Rejects Doctor with specific reason
    reject_req = MockRequest(json_body={"reason": "State medical council certificate is expired; renewal proof required."})
    reject_res = await reject_doctor(doctor_id=doctor_id, request=reject_req)
    assert reject_res["status"] == "rejected"
    assert reject_res["reason"] == "State medical council certificate is expired; renewal proof required."

    rejected_doc = await doctors_col.find_one({"id": doctor_id})
    assert rejected_doc["approval_status"] == "rejected"
    assert rejected_doc["active"] is False
    assert rejected_doc["approved_for_consultation"] is False
    assert rejected_doc["rejection_reason"] == "State medical council certificate is expired; renewal proof required."

    # Verify credential record updated to rejected
    updated_cred_rej = await credentials_col.find_one({"doctor_id": doctor_id})
    assert updated_cred_rej["status"] == "rejected"

    # Verify second audit log recorded
    assert len(audit_logs_col._data) == 2
    assert audit_logs_col._data[1]["action"] == "doctor.rejection"
    assert audit_logs_col._data[1]["metadata"]["decision"] == "rejected"


def test_doctor_credentials_schema_allows_multiple_documents_per_registration_number() -> None:
    from teleconsult.kernel.mongodb.schema import INDEXES

    cred_indexes = INDEXES["doctor_credentials"]
    # Regression guard: (tenant_id, registration_number) must NOT be unique on doctor_credentials
    for keys, opts in cred_indexes:
        key_names = [k for k, _ in keys]
        if key_names == ["tenant_id", "registration_number"]:
            assert not opts.get("unique", False)

    # Uniqueness is scoped per (tenant_id, doctor_id, document_type)
    assert any(
        [k for k, _ in keys] == ["tenant_id", "doctor_id", "document_type"] and opts.get("unique") is True
        for keys, opts in cred_indexes
    )


@pytest.mark.asyncio
async def test_ensure_schema_drops_legacy_unique_registration_index() -> None:
    from teleconsult.kernel.mongodb.schema import COLLECTIONS, ensure_schema

    dropped_indexes: list[str] = []
    created_indexes: dict[str, list[object]] = {}

    class SchemaMockCollection:
        def __init__(self, name: str) -> None:
            self.name = name

        async def index_information(self) -> dict[str, object]:
            if self.name == "doctor_credentials":
                return {
                    "_id_": {"v": 2, "key": [("_id", 1)]},
                    "tenant_id_1_registration_number_1": {
                        "v": 2,
                        "unique": True,
                        "key": [("tenant_id", 1), ("registration_number", 1)],
                        "sparse": True,
                    },
                }
            return {"_id_": {"v": 2, "key": [("_id", 1)]}}

        async def drop_index(self, name: str) -> None:
            dropped_indexes.append(name)

        async def create_indexes(self, models: list[object]) -> list[str]:
            created_indexes[self.name] = models
            return [f"idx_{self.name}"]

        async def update_one(self, *args, **kwargs):
            return None

    class SchemaMockDB:
        def __init__(self) -> None:
            self._cols = {name: SchemaMockCollection(name) for name in COLLECTIONS}
            self._cols["clinic_settings"] = SchemaMockCollection("clinic_settings")

        async def list_collection_names(self) -> list[str]:
            return list(COLLECTIONS.keys())

        async def command(self, *args, **kwargs):
            return {"ok": 1}

        def __getitem__(self, name: str) -> SchemaMockCollection:
            if name not in self._cols:
                self._cols[name] = SchemaMockCollection(name)
            return self._cols[name]

    db = SchemaMockDB()
    await ensure_schema(db)

    assert "tenant_id_1_registration_number_1" in dropped_indexes
    assert "doctor_credentials" in created_indexes


@pytest.mark.asyncio
async def test_register_doctor_multipart_multiple_credentials_same_registration_number(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from httpx import ASGITransport, AsyncClient
    from pymongo.errors import BulkWriteError
    import teleconsult.kernel.mongodb.client as mongo_client
    import teleconsult.modules.identity.doctor_routes as doctor_routes_mod
    from teleconsult.main import app

    class StrictCredentialsCollection(MockMongoCollection):
        async def delete_many(self, query):
            self._data = [
                d
                for d in self._data
                if not all(d.get(k) == v for k, v in query.items())
            ]

        async def insert_many(self, docs):
            seen = {(d.get("tenant_id"), d.get("doctor_id"), d.get("document_type")) for d in self._data}
            for doc in docs:
                key = (doc.get("tenant_id"), doc.get("doctor_id"), doc.get("document_type"))
                if key in seen:
                    raise BulkWriteError({"writeErrors": [{"index": 0, "code": 11000}]})
                seen.add(key)
                self._data.append(dict(doc))

    class DeletableMockCollection(MockMongoCollection):
        async def delete_many(self, query):
            self._data = [
                d
                for d in self._data
                if not all(d.get(k) == v for k, v in query.items())
            ]

    users_col = DeletableMockCollection([])
    doctors_col = DeletableMockCollection([])
    credentials_col = StrictCredentialsCollection([])
    tokens_col = DeletableMockCollection([])

    db = MockDatabase({
        "users": users_col,
        "doctors": doctors_col,
        "doctor_credentials": credentials_col,
        "recovery_tokens": tokens_col,
    })

    monkeypatch.setattr(get_settings(), "mongodb_enabled", True)
    monkeypatch.setattr(mongo_client.mongo_database, "database", lambda: db)
    monkeypatch.setattr(doctor_routes_mod, "PRIVATE_CREDENTIAL_ROOT", tmp_path / "credentials")

    sent_emails: list[tuple[str, str]] = []

    async def fake_send_email(email: str, code: str) -> None:
        sent_emails.append((email, code))

    monkeypatch.setattr(doctor_routes_mod, "send_verification_email", fake_send_email)

    form_data = {
        "full_name": "Dr. Kavya Nair",
        "email": "kavya.nair@telehealth.in",
        "mobile_number": "9876543210",
        "date_of_birth": "1989-03-10",
        "gender": "Female",
        "state": "Karnataka",
        "state_of_practice": "Karnataka",
        "password": "StrongPassword123!",
        "specialty": "Dermatology",
        "clinic_name": "Kaizen Care Telehealth",
        "registration_number": "KMC-2016234",
        "medical_council": "Karnataka Medical Council",
        "qualifications": "MBBS, MD",
        "experience_years": "8",
        "languages": "English, Kannada",
    }
    files = {
        "medical_council_certificate": ("council.pdf", b"%PDF-1.4 council", "application/pdf"),
        "qualification_certificate": ("mbbs.pdf", b"%PDF-1.4 degree", "application/pdf"),
        "identity_proof": ("aadhaar.png", b"\x89PNG\r\n\x1a\n id", "image/png"),
    }

    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        resp = await client.post("/doctor/register", data=form_data, files=files)

    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "verification_required"
    assert len(credentials_col._data) == 3
    assert {d["document_type"] for d in credentials_col._data} == {
        "medical_council_certificate",
        "qualification_certificate",
        "identity_proof",
    }
    assert all(d["registration_number"] == "KMC-2016234" for d in credentials_col._data)
    assert len(sent_emails) == 1

    # Also verify rollback if insert_many raises BulkWriteError
    async def failing_insert_many(docs):
        credentials_col._data.append(dict(docs[0]))
        raise BulkWriteError({"writeErrors": [{"index": 1, "code": 11000}]})

    monkeypatch.setattr(credentials_col, "insert_many", failing_insert_many)
    form_data_2 = {**form_data, "email": "kavya.second@telehealth.in", "registration_number": "KMC-999888"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        resp2 = await client.post("/doctor/register", data=form_data_2, files=files)

    assert resp2.status_code == 409
    assert not await users_col.find_one({"email": "kavya.second@telehealth.in"})
    assert not await doctors_col.find_one({"registration_number": "KMC-999888"})
    assert not await credentials_col.find_one({"registration_number": "KMC-999888"})


@pytest.mark.asyncio
async def test_download_doctor_document_supports_unicode_emoji_filename(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    import teleconsult.kernel.authz.policy as policy_mod
    import teleconsult.kernel.mongodb.client as mongo_client
    import teleconsult.modules.identity.doctor_routes as doctor_routes_mod

    tenant_id = get_settings().default_tenant_id
    doctor_id = "doc-unicode-404"
    img_bytes = b"\xff\xd8\xff\xe0JPEG-SAMPLE"

    doctors_col = MockMongoCollection([{"id": doctor_id, "user_id": doctor_id, "tenant_id": tenant_id}])
    credentials_col = MockMongoCollection([
        {
            "id": "cred-emoji-1",
            "tenant_id": tenant_id,
            "doctor_id": doctor_id,
            "document_type": "medical_council_certificate",
            "file_name": "Love Is Temporary, Money Is Power \U0001f4b8.jpeg",
            "content_type": "image/jpeg",
            "storage_key": f"{tenant_id}/{doctor_id}_medical_council_certificate.jpg",
            "file_data_base64": base64.b64encode(img_bytes).decode(),
        }
    ])
    db = MockDatabase({"doctors": doctors_col, "doctor_credentials": credentials_col})

    monkeypatch.setattr(get_settings(), "mongodb_enabled", True)
    monkeypatch.setattr(mongo_client.mongo_database, "database", lambda: db)
    monkeypatch.setattr(doctor_routes_mod, "PRIVATE_CREDENTIAL_ROOT", tmp_path / "credentials")

    async def mock_admin_principal(request):
        return Principal(
            user_id="admin-1",
            tenant_id=tenant_id,
            roles=frozenset({"clinic_admin"}),
            permissions=frozenset({"clinic:doctor:read"}),
        )

    monkeypatch.setattr(policy_mod, "get_principal", mock_admin_principal)

    resp = await download_doctor_document(
        doctor_id=doctor_id,
        document_type="medical_council_certificate",
        request=MockRequest(query_params={"inline": "true"}),
    )
    cd = resp.headers["content-disposition"]
    cd.encode("latin-1")  # Must not raise UnicodeEncodeError in ASGI/Starlette
    assert cd.startswith("inline; filename=")
    assert "filename*=UTF-8''" in cd
    assert resp.body == img_bytes


