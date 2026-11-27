"""Build the retrieval access filter from the employee record (brief section 4.2).

The filter comes from the HR record and the entitlement data only. Nothing the employee
types, and nothing the model produces, can widen it.
"""

from __future__ import annotations

from kestrel.domain.entitlements import Entitlements
from kestrel.domain.models import Employee
from kestrel.domain.policy_engine import visibility_class
from kestrel.domain.retrieval import ChunkFilter, RetrievalProfile


def access_filter(
    employee: Employee, entitlements: Entitlements, profile: RetrievalProfile
) -> ChunkFilter:
    """The chunks this employee may retrieve under this profile.

    Visibility always applies. With ``filter_role``, only sections for everyone or for the
    employee's current bundle are kept (an employee without a bundle gets none of the
    bundle sections). With ``filter_location``, only sections for everyone or for the
    employee's office are kept.
    """
    grants = entitlements.visibility_grants[visibility_class(employee, entitlements)]
    roles = None
    if profile.filter_role:
        roles = frozenset({"all"} | ({employee.bundle_id} if employee.bundle_id else set()))
    locations = frozenset({"all", employee.office.value}) if profile.filter_location else None
    groups = frozenset(profile.section_groups) if profile.section_groups is not None else None
    return ChunkFilter(
        visibility=frozenset(grants), roles=roles, locations=locations, section_groups=groups
    )
