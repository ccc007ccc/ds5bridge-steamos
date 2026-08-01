#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import tempfile
import urllib.request
from pathlib import Path
from typing import Any


class PayloadError(RuntimeError):
    pass


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise PayloadError(f"JSON root must be an object: {path}")
    return value


def release_url(repository: str, tag: str, name: str) -> str:
    return f"https://github.com/{repository}/releases/download/{tag}/{name}"


def fetch(url: str, output: Path) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "ds5bridge-steamos-payload/1"})
    with urllib.request.urlopen(request, timeout=120) as response, output.open("xb") as handle:
        shutil.copyfileobj(response, handle, length=1024 * 1024)


def stage_file(
    source: Path | None,
    url: str,
    output: Path,
    expected_sha256: str,
    expected_size: int | None,
) -> None:
    temporary = output.parent / f".{output.name}.part"
    try:
        temporary.unlink()
    except FileNotFoundError:
        pass
    if source is None:
        fetch(url, temporary)
    else:
        shutil.copyfile(source, temporary)
    if expected_size is not None and temporary.stat().st_size != expected_size:
        raise PayloadError(f"size mismatch for {output.name}")
    if sha256_file(temporary) != expected_sha256:
        raise PayloadError(f"sha256 mismatch for {output.name}")
    os.chmod(temporary, 0o644)
    os.replace(temporary, output)


def validate_contract(config: dict[str, Any], output: Path) -> None:
    source = config["source"]
    builder = config["builder"]
    plan = load_json(output / source["plan_file"])
    descriptor = load_json(output / builder["descriptor_file"])
    if (
        config.get("schema") != 1
        or plan.get("schema") != 3
        or plan.get("repository") != config.get("repository")
        or plan.get("release_tag") != source["release_tag"]
        or plan.get("source", {}).get("revision") != source["revision"]
    ):
        raise PayloadError("source plan does not match pin")
    archive = plan["source"]["archive"]
    if (
        archive.get("file") != source["archive_file"]
        or archive.get("sha256") != source["archive_sha256"]
        or archive.get("size") != source["archive_size"]
    ):
        raise PayloadError("source archive does not match plan")
    if (
        descriptor.get("schema") != 1
        or descriptor.get("repository") != config.get("repository")
        or descriptor.get("release_tag") != builder["release_tag"]
        or descriptor.get("image") != builder["image"]
        or descriptor.get("context_sha256") != builder["context_sha256"]
    ):
        raise PayloadError("builder descriptor does not match pin")
    descriptor_archive = descriptor.get("archive", {})
    for descriptor_key, pin_key in {
        "file": "archive_file",
        "sha256": "archive_sha256",
        "size": "archive_size",
        "uncompressed_sha256": "uncompressed_sha256",
        "uncompressed_size": "uncompressed_size",
    }.items():
        if descriptor_archive.get(descriptor_key) != builder.get(pin_key):
            raise PayloadError(f"builder archive {descriptor_key} does not match pin")


def prepare(config_path: Path, output: Path, offline_dir: Path | None) -> None:
    config = load_json(config_path)
    repository = config["repository"]
    source = config["source"]
    builder = config["builder"]
    output.mkdir(parents=True, exist_ok=True)
    assets = [
        (
            source["release_tag"],
            source["plan_file"],
            source["plan_sha256"],
            None,
        ),
        (
            source["release_tag"],
            source["archive_file"],
            source["archive_sha256"],
            source["archive_size"],
        ),
        (
            builder["release_tag"],
            builder["descriptor_file"],
            builder["descriptor_sha256"],
            None,
        ),
    ]
    for tag, name, digest, size in assets:
        local = None if offline_dir is None else offline_dir / name
        if local is not None and not local.is_file():
            raise PayloadError(f"offline asset missing: {local}")
        stage_file(local, release_url(repository, tag, name), output / name, digest, size)
    validate_contract(config, output)


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare the immutable kernel source payload")
    parser.add_argument("--config", type=Path, default=Path("config/kernel-source.json"))
    parser.add_argument("--output", type=Path, default=Path("payload/kernel"))
    parser.add_argument("--offline-dir", type=Path)
    arguments = parser.parse_args()
    try:
        prepare(arguments.config, arguments.output, arguments.offline_dir)
    except (OSError, KeyError, ValueError, json.JSONDecodeError, PayloadError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
