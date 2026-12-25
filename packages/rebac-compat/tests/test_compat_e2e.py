from __future__ import annotations

import django
from django.conf import settings

if not settings.configured:
    settings.configure(
        DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}},
        INSTALLED_APPS=["rebac_django"],
        DEFAULT_AUTO_FIELD="django.db.models.BigAutoField",
    )
    django.setup()

import pytest
from django.core.management import call_command
from django.db import connection, models
from rebac import (
    ObjectRef,
    RebacManager,
    RebacMixin,
    RelationshipTuple,
    SubjectRef,
    actor_context,
    check_permission,
    generic_target,
    system_context,
    to_object_ref,
    to_subject_ref,
    write_relationships,
)
from rebac.field_visibility import gated_read_fields, redacted_fields
from rebac.roles import grant, is_role_type, revoke
from rebac.testing import assert_decisions, install_schema

ZED = """
definition auth/user {}
definition angee/role {
    relation member: auth/user
    permission holder = member
}
definition arp/company {
    relation member: auth/user
    relation hr_admin: auth/user
}
definition hr/staff {
    relation admin: angee/role // rebac:const=admin
    relation company: arp/company // rebac:field=company_id

    permission read = company->member + company->hr_admin + admin->holder
    permission read__salary = company->hr_admin + admin->holder
}
"""


class Staff(RebacMixin):
    """Test model using Angee's Meta.rebac_resource_type convention."""

    company_id = models.CharField(max_length=64)
    salary = models.IntegerField(default=0)
    objects = RebacManager["Staff"]()

    class Meta:
        app_label = "rebac_django"
        rebac_resource_type = "hr/staff"


@pytest.fixture(scope="module", autouse=True)
def _migrate_and_create() -> None:
    call_command("migrate", verbosity=0)
    with connection.schema_editor() as editor:
        editor.create_model(Staff)


def test_compat_facade_e2e_with_angee_conventions() -> None:
    install_schema(ZED)
    mia = SubjectRef.of("auth/user", "mia")
    root = SubjectRef.of("auth/user", "root")

    assert is_role_type("angee/role") is True
    assert to_subject_ref("auth/user:mia") == mia

    grant(actor=root, role="angee/role:admin")
    write_relationships([RelationshipTuple(ObjectRef.of("arp/company", "north"), "member", mia)])

    with system_context("seed"):
        staff = Staff.objects.create(company_id="north", salary=100_000)

    assert to_object_ref(staff) == ObjectRef.of("hr/staff", staff.pk)
    assert generic_target(staff).object_type == "hr/staff"
    assert gated_read_fields(Staff) == frozenset({"salary"})

    assert_decisions(
        [
            (mia, "read", staff, True),
            (mia, "read__salary", staff, False),
            (root, "read__salary", staff, True),
        ]
    )

    with actor_context(mia):
        assert redacted_fields(staff) == frozenset({"salary"})

    revoke(actor=root, role="angee/role:admin")
    assert check_permission(root, "read__salary", staff) is False
