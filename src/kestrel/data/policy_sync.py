"""Check that the Markdown Equipment Standard says what ``entitlements.yaml`` says (ADR 0008).

The YAML is the source of truth. :func:`find_drift` lists every place where the readable
policy states a different number, catalogue row or scope, so the drift test and the
re-index command can refuse to proceed.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from kestrel.domain.entitlements import CatalogueItem, Entitlements, RoleBundle
from kestrel.domain.policy_docs import Document, Section


def find_drift(documents: Iterable[Document], entitlements: Entitlements) -> list[str]:
    """Return human-readable drift problems, or an empty list when the two forms agree.

    Args:
        documents: The current (non-quarantined) policy documents.
        entitlements: The structured policy.
    """
    docs = list(documents)
    sections: dict[str, tuple[Section, Document]] = {
        s.code: (s, d) for d in docs for s in d.sections if s.code
    }
    problems: list[str] = []

    problems += _check_version(docs, entitlements)

    cited = [
        *entitlements.clauses.all(),
        *(b.clause for b in entitlements.bundles.values()),
        *(b.refresh_clause for b in entitlements.bundles.values()),
    ]
    for code in dict.fromkeys(cited):
        if code not in sections:
            problems.append(f"{code}: cited by entitlements.yaml but not in any current policy")

    if (found := sections.get(entitlements.clauses.catalogue)) is not None:
        problems += _check_catalogue(found[0], entitlements.catalogue)

    for bundle in entitlements.bundles.values():
        if (found := sections.get(bundle.clause)) is not None:
            problems += _check_bundle(bundle, *found)
        if (found := sections.get(bundle.refresh_clause)) is not None:
            problems += _check_refresh(bundle, found[0])

    threshold = entitlements.exception_threshold_usd
    found = sections.get(entitlements.clauses.cost_threshold)
    if found is not None and f"${threshold:,}" not in found[0].text:
        problems.append(
            f"{found[0].code}: exception threshold ${threshold:,} is not stated in the Markdown"
        )

    limit = entitlements.consumable_max_per_request
    found = sections.get(entitlements.clauses.consumables)
    if found is not None and f"up to {limit} of each" not in found[0].text:
        problems.append(f"{found[0].code}: consumable limit 'up to {limit} of each' is not stated")

    return problems


def _check_version(docs: list[Document], ent: Entitlements) -> list[str]:
    standard = [d for d in docs if d.doc_id == ent.policy_document]
    if not standard:
        return [f"{ent.policy_document}: no current document has this ID"]
    doc = standard[0]
    problems = []
    if doc.version != ent.version:
        problems.append(
            f"{doc.doc_id}: entitlements.yaml is version {ent.version} "
            f"but {doc.source_file} is version {doc.version}"
        )
    if doc.effective_date != ent.effective_date:
        problems.append(
            f"{doc.doc_id}: entitlements.yaml is effective {ent.effective_date} "
            f"but {doc.source_file} is effective {doc.effective_date}"
        )
    return problems


def _check_catalogue(section: Section, catalogue: Mapping[str, CatalogueItem]) -> list[str]:
    rows = {row["Catalogue ID"]: row for row in _table(section.text)}
    problems = []
    for item_id, item in catalogue.items():
        if item_id not in rows:
            problems.append(
                f"{section.code}: {item_id} is in entitlements.yaml but not in the Markdown"
            )
            continue
        row = rows[item_id]
        yaml_side = _describe(item.name, item.category, f"${item.cost_usd:,}", item.tracked)
        md_side = _describe(
            row["Item"], row["Category"], row["Unit cost"], row["Tracked"].lower() == "yes"
        )
        if yaml_side != md_side:
            problems.append(
                f"{section.code}: catalogue row for {item_id} differs: "
                f"entitlements.yaml has {yaml_side}, the Markdown has {md_side}"
            )
    for item_id in rows.keys() - catalogue.keys():
        problems.append(
            f"{section.code}: {item_id} is in the Markdown but not in entitlements.yaml"
        )
    return problems


def _describe(name: str, category: str, cost: str, tracked: bool) -> str:
    return f"({name}, {category}, {cost}, {'tracked' if tracked else 'untracked'})"


def _check_bundle(bundle: RoleBundle, section: Section, doc: Document) -> list[str]:
    where = f"{section.code} ({bundle.bundle_id})"
    problems = []
    if section.roles != (bundle.bundle_id,):
        problems.append(f"{where}: Roles line is {', '.join(section.roles)}")
    if doc.visibility != bundle.visibility:
        problems.append(
            f"{where}: bundle visibility is '{bundle.visibility}' but its section is in a "
            f"'{doc.visibility}' document"
        )

    rows = {row["Category"].strip().lower(): row for row in _table(section.text)}
    consumables = rows.pop("consumables", None)
    md_consumables = _ids(consumables["Catalogue items"]) if consumables else frozenset()
    if md_consumables != bundle.consumables:
        problems.append(
            f"{where}: consumables are {_join(bundle.consumables)} in entitlements.yaml, "
            f"but the Markdown lists {_join(md_consumables) or 'none'}"
        )

    for allowance in bundle.allowances:
        row = rows.pop(allowance.category.value, None)
        stated = _allowance_text(allowance.max_quantity, allowance.items)
        if row is None:
            problems.append(
                f"{where}: {allowance.category} allows {stated} in entitlements.yaml, "
                f"but the Markdown table has no {allowance.category} row"
            )
            continue
        md_stated = _allowance_text(_int(row["Maximum"]), _ids(row["Catalogue items"]))
        if md_stated != stated:
            problems.append(
                f"{where}: {allowance.category} allows {stated} in entitlements.yaml, "
                f"but the Markdown table says {md_stated}"
            )
    for category in rows:
        problems.append(
            f"{where}: the Markdown table lists {category}, which entitlements.yaml doesn't allow"
        )
    return problems


def _check_refresh(bundle: RoleBundle, section: Section) -> list[str]:
    where = f"{section.code} ({bundle.bundle_id})"
    months = bundle.laptop_refresh_months
    if months is None:
        if "not refreshed" not in section.text:
            return [
                f"{where}: entitlements.yaml says laptops are not refreshed; the Markdown doesn't"
            ]
        return []
    if f"{months} months" not in section.text:
        return [f"{where}: refresh cycle {months} months is not stated in the Markdown"]
    return []


def _allowance_text(maximum: int | None, items: frozenset[str]) -> str:
    return f"{maximum} of {_join(items)}"


def _join(ids: Iterable[str]) -> str:
    return ", ".join(sorted(ids))


def _ids(cell: str) -> frozenset[str]:
    return frozenset(part.strip() for part in cell.split(",") if part.strip())


def _int(cell: str) -> int | None:
    head = cell.strip().split(" ")[0]
    return int(head) if head.isdigit() else None


def _table(text: str) -> list[dict[str, str]]:
    """Parse the first Markdown table in ``text`` into rows keyed by header."""
    lines = [line.strip() for line in text.splitlines() if line.strip().startswith("|")]
    if not lines:
        return []
    cells = [[c.strip() for c in line.strip("|").split("|")] for line in lines]
    header, body = cells[0], [row for row in cells[1:] if not set("".join(row)) <= set("-: ")]
    return [dict(zip(header, row, strict=False)) for row in body]
