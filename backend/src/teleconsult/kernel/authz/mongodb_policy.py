"""Explicit application-level authorization for MongoDB repositories."""
from dataclasses import dataclass

_CLINIC_ADMIN_PERMS = frozenset({
    "clinic:doctor:read", "clinic:doctor:approve", "clinic:settings:write",
    "clinic:appointments:read", "clinic:appointments:write", "clinic:patients:read",
    "clinic:reports:read", "clinic:audit:read", "clinic:insurance:read",
    "clinic:insurance:write", "insurance:read", "insurance:write",
})

ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "patient": frozenset({"patient:read:self", "patient:write:self", "appointment:create:self", "insurance:read", "insurance:write", "records:read", "prescription:read", "notification:read"}),
    "doctor": frozenset({"doctor:read:self", "doctor:write:self", "clinical:read:authorized", "clinical:read", "clinical:write", "insurance:read"}),
    "clinic_admin": _CLINIC_ADMIN_PERMS,
    "admin": _CLINIC_ADMIN_PERMS,
    "platform_admin": _CLINIC_ADMIN_PERMS | frozenset({"platform:admin", "platform:policy:read", "platform:policy:write"}),
    "platform_support": frozenset({"support:read:scoped"}),
    "support": frozenset({"support:tickets:assigned"}),
    "support_supervisor": frozenset({"support:tickets:department", "support:tickets:assign", "support:escalations:manage", "support:team:read"}),
    "security_operations": frozenset({"security:audit:read"}),
    "secops": frozenset({"security:audit:read"}),
    "security_ops": frozenset({"security:audit:read"}),
}


@dataclass(frozen=True)
class MongoPrincipal:
    user_id: str
    tenant_id: str
    role: str
    clinic_id: str | None = None
    # Support desk scope (Checkpoint 7): active department IDs and permitted modules,
    # resolved from MongoDB on every request so changes apply to existing sessions.
    department_ids: tuple[str, ...] = ()
    modules: frozenset[str] = frozenset()

    @property
    def permissions(self) -> frozenset[str]:
        return ROLE_PERMISSIONS.get(self.role, frozenset())


def require_permission(principal: MongoPrincipal, permission: str) -> None:
    if permission not in principal.permissions:
        raise PermissionError("MongoDB repository permission denied")


def require_same_tenant(principal: MongoPrincipal, tenant_id: str) -> None:
    if principal.tenant_id != tenant_id:
        raise PermissionError("MongoDB repository tenant scope denied")


def require_self(principal: MongoPrincipal, subject_id: str) -> None:
    if principal.user_id != subject_id:
        raise PermissionError("MongoDB repository subject scope denied")
