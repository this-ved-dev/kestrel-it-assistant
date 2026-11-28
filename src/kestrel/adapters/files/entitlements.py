"""EntitlementCatalog over ``policy/entitlements.yaml`` (the source of truth, ADR 0004)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import yaml

from kestrel.data.entitlements import parse_entitlements
from kestrel.domain.entitlements import Entitlements


class YamlEntitlementCatalog:
    """Reads the YAML file, and re-parses it whenever its contents change.

    The file is small, so hashing it on every call is cheap and, unlike modification times,
    never misses two edits within the same clock tick.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._digest: str | None = None
        self._cached: Entitlements | None = None

    def entitlements(self) -> Entitlements:
        """The entitlements as the file says now.

        Raises:
            ValueError: If the file is not valid entitlement data.
        """
        raw = self._path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if self._cached is None or digest != self._digest:
            self._cached = parse_entitlements(yaml.safe_load(raw))
            self._digest = digest
        return self._cached
