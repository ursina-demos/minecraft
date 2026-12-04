#!/usr/bin/env python3
"""Package the complete public game, excluding personal runtime save state.

One deterministic ZIP is split as a raw byte stream into <=7 MiB files. This
retains large individual OGG tracks while respecting the editor's 8 MiB asset
transport limit. ios_bootstrap reassembles and expands it inside WASM MEMFS.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1] / "Exports" / "VoxelCloneIOS"
PART_BYTES = 7 * 1024 * 1024
SAVE_SUFFIXES = {".vxe", ".vxf", ".vxs", ".vxp"}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def main() -> None:
    project = ROOT / "GameProject"
    payload = ROOT / "GamePayload"
    payload.mkdir(parents=True, exist_ok=True)
    provenance = json.loads((ROOT / "SourceProvenance.json").read_text())
    file_records = {}
    with tempfile.TemporaryDirectory(prefix="voxel-payload-", dir=ROOT) as temporary:
        archive = Path(temporary) / "game.zip"
        with ZipFile(archive, "w", compression=ZIP_DEFLATED, compresslevel=6) as zip_file:
            for source in sorted(project.rglob("*")):
                if not source.is_file() or "__pycache__" in source.parts:
                    continue
                relative = source.relative_to(project).as_posix()
                if (relative == "ios_bootstrap.py"
                        or source.suffix in {".pyc", ".pyo"} | SAVE_SUFFIXES
                        or source.name.startswith("__voxel_")):
                    continue
                if source.is_symlink():
                    raise ValueError(f"Unexpected symlink in exported project: {relative}")
                data = source.read_bytes()
                file_records[relative] = {"size": len(data), "sha256": sha(data)}
                info = ZipInfo(relative, date_time=(2026, 1, 1, 0, 0, 0))
                info.compress_type = ZIP_DEFLATED
                info.external_attr = 0o100644 << 16
                zip_file.writestr(info, data, compresslevel=6)
        # Local gameplay must never personalize a later public release.
        if any(Path(name).suffix in SAVE_SUFFIXES for name in file_records):
            raise ValueError("A public payload cannot contain a saved game")
        archive_digest = hashlib.sha256()
        records = []
        with archive.open("rb") as stream:
            while chunk := stream.read(PART_BYTES):
                name = f"game-{len(records):03d}.part"
                (payload / name).write_bytes(chunk)
                archive_digest.update(chunk)
                records.append({"path": name, "size": len(chunk), "sha256": sha(chunk)})
        live_parts = {record["path"] for record in records}
        for stale in payload.glob("game-*.part"):
            if stale.name not in live_parts:
                stale.unlink()
        # Reopen the actual shipped byte stream and verify every expanded file.
        check_archive = Path(temporary) / "reassembled.zip"
        with check_archive.open("wb") as target:
            for record in records:
                with (payload / record["path"]).open("rb") as source:
                    shutil.copyfileobj(source, target)
        with ZipFile(check_archive) as check:
            if set(check.namelist()) != set(file_records):
                raise ValueError("Payload inventory mismatch")
            for name, record in file_records.items():
                if sha(check.read(name)) != record["sha256"]:
                    raise ValueError(f"Payload readback mismatch: {name}")
        manifest = {
            "version": 1,
            "format": "split-zip-byte-stream",
            "archives": [record["path"] for record in records],
            "part_records": records,
            "archive_sha256": archive_digest.hexdigest(),
            "archive_bytes": archive.stat().st_size,
            "expanded_bytes": sum(record["size"] for record in file_records.values()),
            "file_count": len(file_records),
            "files": file_records,
            "source_seed": provenance["source_seed"],
        }
        (payload / "payload_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        shutil.copy2(project / "ios_bootstrap.py", payload / "ios_bootstrap.py")
    print(json.dumps({key: manifest[key] for key in ("archive_bytes", "expanded_bytes", "file_count", "archives", "archive_sha256")}))


if __name__ == "__main__":
    main()
