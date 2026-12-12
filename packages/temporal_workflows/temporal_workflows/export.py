"""Pure preflight and deterministic export for legacy workflow state.

Retained after the custom-engine deletion as the cutover-evidence format:
scripts/export-legacy-workflow-state.py produces these artifacts from a
pre-deletion database snapshot.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any


_TABLE_KEYS: dict[str, tuple[str, ...]] = {
    "workflow_leases": ("org_id", "workflow_id"),
    "workflow_idempotency": ("org_id", "key"),
    "workflow_cancellations": ("org_id", "workflow_id"),
    "workflow_checkpoints": ("org_id", "workflow_id", "version"),
}


class WorkflowExportValidationError(ValueError):
    """Legacy state cannot be exported without losing tenant/key integrity."""


def _canonical(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise WorkflowExportValidationError("Workflow export contains non-JSON data.") from exc


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def export_legacy_workflow_state(
    tables: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, Any]:
    """Validate supplied table snapshots and return a stable payload+checksum manifest.

    This function performs no database, filesystem, or network I/O. It validates
    the tenant keys and primary-key constraints present in the legacy schema;
    those tables declare no foreign keys between one another.
    """
    if not isinstance(tables, Mapping) or set(tables) != set(_TABLE_KEYS):
        raise WorkflowExportValidationError(
            "Snapshot must contain exactly the four legacy workflow tables."
        )

    output_tables: dict[str, list[dict[str, Any]]] = {}
    table_manifest: dict[str, dict[str, Any]] = {}
    for table_name in sorted(_TABLE_KEYS):
        rows = tables[table_name]
        if isinstance(rows, (str, bytes)) or not isinstance(rows, Sequence):
            raise WorkflowExportValidationError(f"{table_name} must be a sequence of rows.")
        normalized: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        for index, row in enumerate(rows):
            if not isinstance(row, Mapping):
                raise WorkflowExportValidationError(f"{table_name}[{index}] must be an object.")
            org_id = row.get("org_id")
            if not isinstance(org_id, str) or not org_id.strip():
                raise WorkflowExportValidationError(
                    f"{table_name}[{index}] has missing tenant ownership."
                )
            for field in _TABLE_KEYS[table_name]:
                value = row.get(field)
                if field == "version" and table_name == "workflow_checkpoints":
                    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                        raise WorkflowExportValidationError(
                            f"{table_name}[{index}].version must be a positive integer."
                        )
                elif not isinstance(value, str) or not value.strip():
                    raise WorkflowExportValidationError(
                        f"{table_name}[{index}].{field} must be non-empty."
                    )
            canonical_row = dict(row)
            canonical_row["org_id"] = org_id.strip()
            key = _canonical([canonical_row[field] for field in _TABLE_KEYS[table_name]])
            if key in seen_keys:
                raise WorkflowExportValidationError(
                    f"{table_name} contains a duplicate primary key."
                )
            seen_keys.add(key)
            _canonical(canonical_row)
            normalized.append(canonical_row)

        normalized.sort(key=_canonical)
        table_json = _canonical(normalized)
        output_tables[table_name] = normalized
        table_manifest[table_name] = {
            "row_count": len(normalized),
            "sha256": _sha256(table_json),
        }

    manifest_body = {"format": "orqestra-legacy-workflow-export-v1", "tables": table_manifest}
    manifest = {**manifest_body, "sha256": _sha256(_canonical(manifest_body))}
    return {"tables": output_tables, "manifest": manifest}
