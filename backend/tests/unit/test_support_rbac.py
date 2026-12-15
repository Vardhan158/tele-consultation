import pytest

from teleconsult.kernel.authz.mongodb_policy import MongoPrincipal
from teleconsult.kernel.authz.policy import Principal
from teleconsult.modules.admin.support_dashboard_routes import refund_approver
from teleconsult.services import support_rbac as rbac


class _Cursor:
    def __init__(self, items):
        self._items = items

    def __aiter__(self):
        self._iter = iter(self._items)
        return self

    async def __anext__(self):
        try:
            return next(self._iter)
        except StopIteration as exc:
            raise StopAsyncIteration from exc


class _Departments:
    def __init__(self, items):
        self.items = items

    def find(self, query, _projection=None):
        ids = set(query["id"]["$in"])
        return _Cursor([d for d in self.items if d["id"] in ids and d.get("active", True)])


DEPTS = [
    {"id": "d-tech", "key": "technical", "ticket_categories": ["technical", "video_connection"], "modules": ["tickets", "video"], "active": True},
    {"id": "d-gen", "key": "general", "ticket_categories": ["general"], "modules": ["tickets", "patients"], "active": True},
    {"id": "d-off", "key": "finance", "ticket_categories": ["billing"], "modules": ["payments"], "active": False},
]
DB = {"support_departments": _Departments(DEPTS)}


def _p(role: str, departments=(), modules=()) -> MongoPrincipal:
    return MongoPrincipal(user_id="u1", tenant_id="t1", role=role,
                          department_ids=tuple(departments), modules=frozenset(modules))


def test_capabilities_never_grant_refunds_or_clinical_records() -> None:
    for role in ("support", "support_supervisor", "clinic_admin"):
        caps = rbac.capabilities(_p(role))
        assert caps["can_approve_refunds"] is False
        assert caps["can_view_clinical_records"] is False
    assert rbac.capabilities(_p("support"))["can_assign"] is False
    assert rbac.capabilities(_p("support_supervisor"))["can_assign"] is True
    assert rbac.capabilities(_p("support_supervisor"))["can_manage_staff"] is False


def test_modules_follow_departments() -> None:
    agent = _p("support", ["d-tech"], ["tickets", "video"])
    assert rbac.has_module(agent, "video") and not rbac.has_module(agent, "payments")
    assert not rbac.has_module(agent, "team")
    supervisor = _p("support_supervisor", ["d-tech"], ["tickets", "video"])
    assert rbac.has_module(supervisor, "team") and not rbac.has_module(supervisor, "payments")
    assert rbac.has_module(_p("clinic_admin"), "payments")


@pytest.mark.asyncio
async def test_scope_clause_agent_requires_assignment_and_department() -> None:
    clause = await rbac.ticket_scope_clause(DB, _p("support", ["d-tech"]))
    department_clause, assignment = clause["$and"]
    assert assignment == {"assigned_to": "u1"}
    assert {"department_id": {"$in": ["d-tech"]}} in department_clause["$or"]


@pytest.mark.asyncio
async def test_scope_clause_supervisor_department_only_and_general_covers_uncategorised() -> None:
    clause = await rbac.ticket_scope_clause(DB, _p("support_supervisor", ["d-tech", "d-gen"]))
    assert "$and" not in clause
    assert {"department_id": None, "category": {"$in": [None, ""]}} in clause["$or"]


@pytest.mark.asyncio
async def test_scope_fails_closed_without_active_departments() -> None:
    assert await rbac.ticket_scope_clause(DB, _p("support")) == {"id": {"$in": []}}
    assert await rbac.ticket_scope_clause(DB, _p("support_supervisor", ["d-off"])) == {"id": {"$in": []}}
    assert await rbac.ticket_scope_clause(DB, _p("clinic_admin")) is None


def test_clinical_fields_are_redacted() -> None:
    redacted = rbac.redact_clinical_fields({"full_name": "X", "allergies": ["a"], "blood_group": "O+", "medications": []})
    assert redacted == {"full_name": "X"}


@pytest.mark.asyncio
async def test_support_supervisor_cannot_approve_refunds() -> None:
    supervisor = Principal(user_id="s", tenant_id="t", roles=frozenset({"support_supervisor"}),
                           permissions=frozenset({"support:agent", "support:supervise", "refund:read", "refund:approve"}))
    with pytest.raises(Exception) as denied:
        await refund_approver(supervisor)
    assert getattr(denied.value, "status_code", None) == 403
