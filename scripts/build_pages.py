"""Assemble a static site from the same runtime and game archive as the iOS app."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import zipfile


ROOT = Path(__file__).resolve().parents[1]
EXPORT = ROOT / "Exports" / "VoxelCloneIOS"
RUNTIME_FILES = ("scene_viewer.html", "editor.js", "editor.wasm", "editor.data",
                 "ursina_runtime_overlay.zip")
IPA = "VoxelCloneIOS-UNSIGNED-arm64.ipa"


def build(destination):
    docs = ROOT / "docs"
    payload = EXPORT / "GamePayload"
    manifest = json.loads((payload / "payload_manifest.json").read_text())
    records = manifest["part_records"]
    parts = [record["path"] for record in records]
    if parts != manifest["archives"] or any(Path(name).name != name for name in parts):
        raise ValueError("Invalid game archive manifest")
    digest = hashlib.sha256()
    for record in records:
        data = (payload / record["path"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != record["sha256"]:
            raise ValueError(f"Game archive part failed verification: {record['path']}")
        digest.update(data)
    if digest.hexdigest() != manifest["archive_sha256"]:
        raise ValueError("Game archive failed verification")

    for required in ("index.html", "play/index.html", "test.html", f"downloads/{IPA}"):
        if not (docs / required).is_file():
            raise FileNotFoundError(docs / required)
    with zipfile.ZipFile(docs / "downloads" / IPA) as app:
        for folder, source, names in (
            ("GamePayload", payload, ["payload_manifest.json", "ios_bootstrap.py", *parts]),
            ("WebRuntime", EXPORT / "Runtime" / "WebRuntime", RUNTIME_FILES),
        ):
            for name in names:
                member = f"Payload/VoxelCloneIOS.app/{folder}/{name}"
                if app.read(member) != (source / name).read_bytes():
                    raise ValueError(f"The iOS release and the website differ in {member}")
    if destination.exists() and any(destination.iterdir()):
        raise ValueError("Choose a new or empty output directory")
    destination.mkdir(parents=True, exist_ok=True)
    shutil.copytree(docs, destination, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns(".DS_Store", "__pycache__"))
    runtime_out = destination / "play" / "runtime"
    runtime_out.mkdir()
    for name in RUNTIME_FILES:
        shutil.copyfile(EXPORT / "Runtime" / "WebRuntime" / name, runtime_out / name)
    payload_out = destination / "play" / "payload"
    payload_out.mkdir()
    for name in ["payload_manifest.json", "ios_bootstrap.py", *parts]:
        shutil.copyfile(payload / name, payload_out / name)
    notices = destination / "notices"
    shutil.copytree(ROOT / "third-party", notices)
    shutil.copyfile(EXPORT / "GameProject" / "THIRD_PARTY_ASSETS.md",
                    notices / "game-assets.txt")
    (destination / ".nojekyll").touch()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="new or empty site directory")
    build(parser.parse_args().destination.resolve())
