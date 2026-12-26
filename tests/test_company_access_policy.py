import pytest

from company_access_policy import capabilities_for_role, has_capability


def test_company_brain_and_routing_capabilities_are_explicit_and_role_scoped():
    assert has_capability("owner", "company_brain.review")
    assert has_capability("admin", "budget.policy.request")
    assert has_capability("manager", "tasks.route")
    assert has_capability("manager", "tasks.assign_agents")
    assert not has_capability("manager", "budget.policy.request")
    assert not has_capability("member", "company_brain.review")
    assert not has_capability("hr", "platform.approval.execute")


def test_only_platform_superadmin_has_platform_approval_capabilities():
    assert has_capability("superadmin", "platform.approval.review")
    assert has_capability("superadmin", "platform.approval.execute")
    assert has_capability("superadmin", "budget.policy.approve")
    for role in ("owner", "admin", "manager", "member", "hr", "unknown"):
        assert not has_capability(role, "platform.approval.execute")


def test_unknown_roles_and_wildcard_capabilities_fail_closed():
    assert not has_capability("unknown", "company_brain.read")
    assert not has_capability("owner", "*")
    assert capabilities_for_role("unknown") == []
    assert capabilities_for_role("owner") == sorted(capabilities_for_role("owner"))


def test_role_capability_projection_is_immutable():
    caps = capabilities_for_role("owner")
    caps.append("platform.approval.execute")
    assert not has_capability("owner", "platform.approval.execute")
