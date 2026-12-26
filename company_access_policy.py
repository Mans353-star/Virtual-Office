"""Static, fail-closed role capabilities for tenant Company Brain and governance.

AI/Company Brain content is never an authorization source. Only this code-owned
allowlist and the authenticated tenant/platform identity decide capabilities.
"""
from types import MappingProxyType

ROLE_CAPABILITIES = MappingProxyType({
    "owner": frozenset({
        "company_brain.read", "company_brain.submit", "company_brain.review",
        "approval.request", "budget.policy.request", "tasks.route", "tasks.assign_agents",
    }),
    "admin": frozenset({
        "company_brain.read", "company_brain.submit", "company_brain.review",
        "approval.request", "budget.policy.request", "tasks.route", "tasks.assign_agents",
    }),
    "member": frozenset({
        "company_brain.read", "company_brain.submit",
    }),
    "hr": frozenset({
        "company_brain.read", "company_brain.submit",
    }),
    "manager": frozenset({
        "company_brain.read", "tasks.route", "tasks.assign_agents",
    }),
    "superadmin": frozenset({
        "company_brain.read", "company_brain.submit", "company_brain.review",
        "platform.approval.review", "platform.approval.execute",
        "budget.policy.approve",
    }),
})


def has_capability(role, capability):
    """Unknown roles/capabilities deny by default; no wildcards or inherited grants."""
    return str(capability or "") in ROLE_CAPABILITIES.get(str(role or ""), frozenset())


def capabilities_for_role(role):
    """Return a stable, sorted capability projection for an authenticated role."""
    return sorted(ROLE_CAPABILITIES.get(str(role or ""), frozenset()))
