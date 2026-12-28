"""Deployment pinning guards: image digests and dependency parity.

These tests parse repository files only (no Docker, no network) so they run
in the normal suite and fail before a drifted Dockerfile or an unpinned
Compose image can merge.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

_LOCAL_BUILD_IMAGES = {"orqestra-postgres:local", "orqestra-postgres:test"}
_REMOVED_WORKFLOW_TABLES = {
    "workflow_leases",
    "workflow_idempotency",
    "workflow_cancellations",
    "workflow_checkpoints",
}


def _dockerfile_runtime_dependencies() -> set[str]:
    text = (ROOT / "Dockerfile.control").read_text(encoding="utf-8")
    install_block = re.search(
        r"pip install --no-cache-dir \\\n((?:[ \t]+\"[^\"]+\"[ \t]*\\?\n)+)",
        text,
    )
    assert install_block is not None, "Dockerfile.control pip install block not found"
    return set(re.findall(r'"([^"]+)"', install_block.group(1)))


def test_control_image_dependencies_match_pyproject():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    declared = set(project["project"]["dependencies"])
    installed = _dockerfile_runtime_dependencies()
    assert installed == declared, (
        f"Dockerfile.control drifted from pyproject.toml: "
        f"missing={sorted(declared - installed)} extra={sorted(installed - declared)}"
    )


def test_control_image_pythonpath_covers_every_package():
    text = (ROOT / "Dockerfile.control").read_text(encoding="utf-8")
    path_match = re.search(r'PYTHONPATH="([^"]+)"', text)
    assert path_match is not None, "Dockerfile.control PYTHONPATH not found"
    pythonpath = path_match.group(1)
    package_dirs = sorted(
        entry.name
        for entry in (ROOT / "packages").iterdir()
        if entry.is_dir() and (entry / entry.name).is_dir()
    )
    assert package_dirs, "no packages discovered"
    for package_dir in package_dirs:
        assert f"/app/packages/{package_dir}" in pythonpath, (
            f"packages/{package_dir} is missing from Dockerfile.control PYTHONPATH"
        )


def test_every_compose_image_is_digest_pinned_or_locally_built():
    compose_files = sorted(ROOT.glob("docker-compose*.yml"))
    assert compose_files
    violations: list[str] = []
    for compose_file in compose_files:
        for line in compose_file.read_text(encoding="utf-8").splitlines():
            match = re.match(r"\s*image:\s*(\S+)\s*$", line)
            if match is None:
                continue
            image = match.group(1)
            if image in _LOCAL_BUILD_IMAGES:
                continue
            if "@sha256:" in image or "@${" in image:
                continue
            violations.append(f"{compose_file.name}: {image}")
    assert violations == [], f"unpinned images: {violations}"


def test_workflow_actions_are_pinned_to_commit_shas():
    violations: list[str] = []
    for workflow in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        for line_number, line in enumerate(
            workflow.read_text(encoding="utf-8").splitlines(), start=1
        ):
            match = re.search(r"\buses:\s*[^@\s]+@([^\s#]+)", line)
            if match is not None and not re.fullmatch(r"[0-9a-f]{40}", match.group(1)):
                violations.append(f"{workflow.name}:{line_number}: {match.group(1)}")
    assert violations == [], f"workflow actions are not immutable: {violations}"


def test_dockerfile_base_images_are_digest_pinned():
    violations: list[str] = []
    for dockerfile in sorted(ROOT.glob("Dockerfile*")):
        for line_number, line in enumerate(
            dockerfile.read_text(encoding="utf-8").splitlines(), start=1
        ):
            if line.startswith("FROM ") and "@sha256:" not in line:
                violations.append(f"{dockerfile.name}:{line_number}")
    assert violations == [], f"unpinned Dockerfile base images: {violations}"


def test_staging_scaling_uses_reverse_proxy_only():
    base = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    staging = (ROOT / "docker-compose.staging.yml").read_text(encoding="utf-8")
    nginx = (ROOT / "apps/experience-web/nginx.conf").read_text(encoding="utf-8")
    caddy = (ROOT / "deploy/staging/Caddyfile").read_text(encoding="utf-8")

    assert "deploy:" not in base
    assert "deploy:" not in staging
    assert "web:\n    ports: !reset []" in staging
    assert '127.0.0.1:${ORQESTRA_STAGING_PORT:-8080}:80' in staging
    assert "reverse_proxy web:8080" in caddy
    assert "lb_policy round_robin" in caddy
    assert "resolver 127.0.0.11" in nginx
    assert "set $control_backend http://control:8000" in nginx
    assert "proxy_pass $control_backend" in nginx


def test_release_workflow_requires_immutable_provenance_and_sbom():
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text(
        encoding="utf-8"
    )
    assert "tags: |" in text
    assert "${{ github.sha }}" in text
    assert text.count("provenance: true") == 3
    assert text.count("sbom: true") == 3


def _main_compose_service_blocks() -> dict[str, str]:
    lines = (ROOT / "docker-compose.yml").read_text(encoding="utf-8").splitlines()
    blocks: dict[str, list[str]] = {}
    current: str | None = None
    in_services = False
    for line in lines:
        if line.startswith("services:"):
            in_services = True
            continue
        if in_services and line and not line[0].isspace():
            break
        if not in_services:
            continue
        match = re.match(r"^  ([\w-]+):\s*$", line)
        if match:
            current = match.group(1)
            blocks[current] = []
        elif current is not None:
            blocks[current].append(line)
    return {name: "\n".join(block) for name, block in blocks.items()}


def test_main_compose_services_are_hardened():
    services = _main_compose_service_blocks()
    assert services, "no services parsed from docker-compose.yml"
    violations = []
    for name, block in sorted(services.items()):
        for directive in ("read_only: true", "cap_drop:", "no-new-privileges:true"):
            if directive not in block:
                violations.append(f"{name}: missing {directive}")
    assert violations == [], f"unhardened services: {violations}"


def test_migration_tables_are_recorded_and_forced_rls_is_declared():
    """Prevent new durable tenant tables from bypassing the isolation inventory."""
    migration_text = "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted((ROOT / "migrations").glob("*.sql"))
    )
    declared = set(
        re.findall(
            r"CREATE TABLE IF NOT EXISTS\s+([a-z_]+)\s*\(",
            migration_text,
            flags=re.IGNORECASE,
        )
    )
    current = declared - _REMOVED_WORKFLOW_TABLES
    inventory_text = (ROOT / "docs/tenant-isolation-inventory.md").read_text(
        encoding="utf-8"
    )
    inventory = set(
        re.findall(r"^\| `([a-z_]+)` \|", inventory_text, flags=re.MULTILINE)
    )
    assert current <= inventory, (
        "migration tables missing from docs/tenant-isolation-inventory.md: "
        f"{sorted(current - inventory)}"
    )

    forced_tables = set(
        re.findall(
            r"ALTER TABLE\s+([a-z_]+)\s+FORCE ROW LEVEL SECURITY",
            migration_text,
            flags=re.IGNORECASE,
        )
    )
    assert current <= forced_tables, (
        "migration tables missing FORCE ROW LEVEL SECURITY: "
        f"{sorted(current - forced_tables)}"
    )
