"""Start the complete copied voxel game in the bundled iOS Python runtime.

Ursina( is constructed by main.main(), after compatibility hooks are installed.
The marker also prevents the editor's automatic singleton bootstrap.
"""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
import hashlib
import json
import shutil
from zipfile import ZipFile


def _install_project_payload() -> None:
    """Join raw archive parts on MEMFS and expand one member at a time."""
    root = Path("/src")
    archive_root = root / "__voxel_archives"
    manifest_path = archive_root / "payload_manifest.json"
    if not manifest_path.is_file():
        manifest_path = root / "__voxel_payload_manifest.json"
        archive_root = root
    manifest = json.loads(manifest_path.read_text()) if manifest_path.is_file() else {}
    records = manifest.get("archives", [])
    part_records = manifest.get("part_records", [])
    if isinstance(part_records, list):
        part_records = {record.get("path", record.get("name")): record
                        for record in part_records if isinstance(record, dict)}
    if records:
        parts = []
        for record in records:
            name = record if isinstance(record, str) else record["path"]
            relative = PurePosixPath(name)
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError("unsafe voxel archive part path")
            metadata = part_records.get(name, {}) if isinstance(part_records, dict) else {}
            parts.append((archive_root / str(relative), record if isinstance(record, dict) else metadata))
    else:
        parts = [(path, {}) for path in sorted(archive_root.glob("game-*.part"))]
    if not parts:
        # Also permits the editor to run an already-expanded GameProject.
        print("[Voxel iOS] Project payload already expanded", flush=True)
        return
    print(f"[Voxel iOS] Joining {len(parts)} project archive parts", flush=True)
    archive_path = root / "__voxel_game.zip"
    with archive_path.open("wb") as target:
        for part, record in parts:
            digest = hashlib.sha256()
            count = 0
            with part.open("rb") as source:
                for block in iter(lambda: source.read(256 * 1024), b""):
                    target.write(block)
                    digest.update(block)
                    count += len(block)
            if isinstance(record, dict):
                if "size" in record and count != record["size"]:
                    raise ValueError("voxel archive part length mismatch")
                if "sha256" in record and digest.hexdigest() != record["sha256"]:
                    raise ValueError("voxel archive part hash mismatch")
    with ZipFile(archive_path) as archive:
        members = archive.infolist()
        print(f"[Voxel iOS] Extracting {len(members)} project files", flush=True)
        for member in members:
            relative = PurePosixPath(member.filename)
            if (relative.is_absolute() or ".." in relative.parts
                    or "\\" in member.filename
                    or (member.external_attr >> 16) & 0o170000 == 0o120000):
                raise ValueError("unsafe voxel archive member")
            destination = root / str(relative)
            if member.is_dir():
                destination.mkdir(parents=True, exist_ok=True)
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as source, destination.open("wb") as target:
                shutil.copyfileobj(source, target, length=256 * 1024)
    archive_path.unlink()
    for part, _record in parts:
        backing = part.resolve()
        part.unlink()
        # The editor mounts project assets as symlinks. Removing only our alias
        # would retain every compressed part in its internal MEMFS staging tree.
        if backing != part and str(backing).startswith("/__ursina_project_assets/"):
            backing.unlink(missing_ok=True)
    print("[Voxel iOS] Project payload installed", flush=True)


def start() -> None:
    # Preserve the desktop world's deterministic terrain. Only streaming and
    # upload budgets are adjusted below; the RPi terrain profile is different.
    os.environ["VOXEL_IOS"] = "1"
    os.environ["VOXEL_PROFILE"] = "desktop"
    os.environ.setdefault("VOXEL_RENDER_DISTANCE", "2")

    _install_project_payload()

    import ios_runtime

    print("[Voxel iOS] Installing runtime compatibility", flush=True)
    ios_runtime.install()
    import main

    print("[Voxel iOS] Entering complete game", flush=True)
    main.main()


if __name__ == "__main__":
    start()
