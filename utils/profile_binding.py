"""Profile binding helpers for ISA-JSON investigations.

An *investigation binding* records which profile (identity) generated or
owns an investigation, so that a later session can tell whether the active
profile matches the data it is looking at.  The binding is deliberately
small and dependency-light: a ``profile`` block on the investigation JSON::

    "profile": {
        "id": "neutral",
        "name": "default",
        "namespace": "https://example.org/onto#",
        "version": "1.0.0"
    }

The block is *additive* and *optional*.  Investigation files without one are
treated as unbound ("legacy") and always match.  Nothing here mutates the
current single-profile behaviour: writing is opt-in (new GUI investigations
and the batch ``--bind-profile`` flag) and reading never raises.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Union

#: Key that carries the binding block on an investigation JSON document.
BINDING_KEY = "profile"

__all__ = [
    "BINDING_KEY",
    "ProfileBinding",
    "binding_matches",
    "describe_binding",
    "read_binding",
    "write_binding",
]

#: Accepted binding sources: a path to an investigation JSON or a loaded dict.
BindingSource = Union[str, Path, Mapping[str, Any]]


@dataclass(frozen=True)
class ProfileBinding:
    """The profile an investigation is bound to.

    Every field is optional (defaults to ``""``) because bindings written by
    older tooling may carry only an id, only a name, or only a namespace.
    """

    id: str = ""
    name: str = ""
    namespace: str = ""
    version: str = ""


def _as_mapping(source: BindingSource) -> Optional[Mapping[str, Any]]:
    """Return *source* as a mapping, or ``None`` when it cannot be read.

    A string/``Path`` is treated as an investigation-JSON file and parsed;
    a mapping is returned as-is.  Missing files, invalid JSON and non-object
    documents all yield ``None`` (never raise).
    """
    if isinstance(source, Mapping):
        return source
    if isinstance(source, (str, Path)):
        try:
            with open(source, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError, TypeError):
            return None
        return data if isinstance(data, dict) else None
    return None


def _binding_block(data: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    """Return the binding block from *data* (top-level, else nested).

    Lightweight investigation JSON keeps the block at the top level.  For
    robustness a full ISA-JSON document (``{"investigation": {...}}``) is
    also searched, though current writers use the top-level form.
    """
    block = data.get(BINDING_KEY)
    if isinstance(block, dict):
        return block
    investigation = data.get("investigation")
    if isinstance(investigation, dict):
        nested = investigation.get(BINDING_KEY)
        if isinstance(nested, dict):
            return nested
    return None


def _text(block: Mapping[str, Any], key: str) -> str:
    """Return a stripped string field from *block*, or ``""``."""
    value = block.get(key)
    return value.strip() if isinstance(value, str) else ""


def read_binding(source: BindingSource) -> Optional[ProfileBinding]:
    """Read the profile binding from an investigation JSON file or dict.

    Tolerant by design: a missing file, malformed JSON, a missing/empty
    ``profile`` block, or a block whose fields are all blank returns
    ``None``.  Never raises.
    """
    data = _as_mapping(source)
    if data is None:
        return None
    block = _binding_block(data)
    if block is None:
        return None

    binding = ProfileBinding(
        id=_text(block, "id"),
        name=_text(block, "name"),
        namespace=_text(block, "namespace"),
        version=_text(block, "version"),
    )
    if not (binding.id or binding.name or binding.namespace or binding.version):
        return None
    return binding


def _identity_value(identity: Any, key: str) -> str:
    """Read *key* from a profile identity (dataclass or mapping), stripped.

    ``identity`` may be a :class:`~utils.config_loader.ProfileIdentity`
    dataclass or any mapping with the same keys.  Missing values are
    ``""`` — this is shared by matching and writing.
    """
    if identity is None:
        return ""
    if isinstance(identity, Mapping):
        value = identity.get(key)
    else:
        value = getattr(identity, key, "")
    return value.strip() if isinstance(value, str) else ""


def binding_matches(binding: Optional[ProfileBinding], identity: Any) -> bool:
    """Return whether *binding* is compatible with the active *identity*.

    An absent binding (``None``) is unbound/legacy and always matches.
    The comparison uses the binding id first, falling back to the name and
    then the namespace only when the id is missing, so ids stay the primary
    contract while older/partial bindings remain usable.
    """
    if binding is None:
        return True

    if binding.id:
        return binding.id == _identity_value(identity, "id")
    if binding.name and binding.name == _identity_value(identity, "name"):
        return True
    if binding.namespace:
        return binding.namespace == _identity_value(identity, "namespace")
    # A name was present but did not match and there is no namespace to
    # fall back to: this is a mismatch, not an unbound (legacy) investigation.
    return not binding.name


def describe_binding(
    binding: Optional[ProfileBinding],
    identity: Any = None,
) -> str:
    """Return a short human-readable description of *binding*.

    Examples: ``"Unbound (legacy)"``, ``"Bound to example"`` and
    ``"Bound to example — active profile differs"``.  When *identity* is
    ``None`` the caller only wants the binding label, so no mismatch is
    reported.
    """
    if binding is None:
        return "Unbound (legacy)"

    label = binding.name or binding.id or "profile"
    if identity is None or binding_matches(binding, identity):
        return f"Bound to {label}"
    return f"Bound to {label} — active profile differs"


def write_binding(target_dict: Any, identity: Any) -> None:
    """Write the *identity* binding into *target_dict* in place.

    Used by new-investigation creation (GUI) and the opt-in batch path.
    A non-dict target is ignored; existing callers that never opt in are
    completely unaffected.
    """
    if not isinstance(target_dict, dict):
        return
    target_dict[BINDING_KEY] = {
        "id": _identity_value(identity, "id"),
        "name": _identity_value(identity, "name"),
        "namespace": _identity_value(identity, "namespace"),
        "version": _identity_value(identity, "version"),
    }
