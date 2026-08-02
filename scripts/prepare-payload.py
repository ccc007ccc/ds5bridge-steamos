#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
from pathlib import Path
from typing import Any


class PayloadError(RuntimeError):
    pass


ROOT = Path(__file__).resolve().parents[1]
HEX_40 = re.compile(r"^[a-f0-9]{40}$")
HEX_64 = re.compile(r"^[a-f0-9]{64}$")
GITHUB_REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def matches(pattern: re.Pattern[str], value: object) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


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


def validate_kernel_config(config: dict[str, Any]) -> None:
    source = config.get("source")
    builder = config.get("builder")
    if (
        config.get("schema") != 2
        or set(config) != {"schema", "source", "builder"}
        or not isinstance(source, dict)
        or not isinstance(builder, dict)
    ):
        raise PayloadError("kernel payload pin is invalid")
    source_archive = source.get("archive")
    builder_archive = builder.get("archive")
    if (
        set(source) != {"repository", "revision", "date_epoch", "archive"}
        or not matches(GITHUB_REPOSITORY, source.get("repository"))
        or not matches(HEX_40, source.get("revision"))
        or not isinstance(source.get("date_epoch"), int)
        or isinstance(source.get("date_epoch"), bool)
        or source["date_epoch"] <= 0
        or not isinstance(source_archive, dict)
        or set(source_archive) != {"file", "format", "root", "sha256", "size"}
        or source_archive.get("file") != "ds5bridge-kernel-source.tar.zst"
        or source_archive.get("format") != "tar.zst"
        or source_archive.get("root") != "ds5bridge-kernel"
        or not matches(HEX_64, source_archive.get("sha256"))
        or not isinstance(source_archive.get("size"), int)
        or isinstance(source_archive.get("size"), bool)
        or source_archive["size"] <= 0
    ):
        raise PayloadError("kernel source pin is invalid")
    if (
        set(builder)
        != {
            "repository",
            "tag",
            "architecture",
            "image",
            "base_image",
            "context_sha256",
            "archive",
        }
        or not matches(GITHUB_REPOSITORY, builder.get("repository"))
        or not isinstance(builder.get("tag"), str)
        or re.fullmatch(r"[A-Za-z0-9._+-]+", builder["tag"]) is None
        or builder.get("architecture") != "x86_64"
        or not isinstance(builder.get("image"), str)
        or not builder["image"].startswith("localhost/ds5bridge-steamos-builder:")
        or not isinstance(builder.get("base_image"), str)
        or re.fullmatch(r"[^\s]+@sha256:[a-f0-9]{64}", builder["base_image"]) is None
        or not matches(HEX_64, builder.get("context_sha256"))
        or not isinstance(builder_archive, dict)
        or set(builder_archive) != {"file", "format", "sha256", "size"}
        or builder_archive.get("file")
        != "ds5bridge-steamos-builder-x86_64.oci.tar.zst"
        or builder_archive.get("format") != "oci-archive.zst"
        or not matches(HEX_64, builder_archive.get("sha256"))
        or not isinstance(builder_archive.get("size"), int)
        or isinstance(builder_archive.get("size"), bool)
        or builder_archive["size"] <= 0
    ):
        raise PayloadError("SteamOS builder pin is invalid")


def default_kernel_checkout() -> Path | None:
    configured = os.environ.get("DS5BRIDGE_KERNEL_CHECKOUT")
    candidates = [] if configured is None else [Path(configured)]
    candidates.extend((ROOT.parent / "ds5bridge-kernel", ROOT / ".kernel-source"))
    for candidate in candidates:
        resolved = candidate.expanduser().resolve()
        if (resolved / ".git").exists():
            return resolved
    return None


def build_source_archive(checkout: Path, source: dict[str, Any], output: Path) -> None:
    revision = source["revision"]
    try:
        commit = subprocess.run(
            ["git", "-C", str(checkout), "rev-parse", "--verify", f"{revision}^{{commit}}"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        date_epoch = subprocess.run(
            ["git", "-C", str(checkout), "show", "-s", "--format=%ct", revision],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError) as error:
        raise PayloadError(f"cannot read pinned kernel commit from {checkout}") from error
    if commit != revision or date_epoch != str(source["date_epoch"]):
        raise PayloadError("kernel checkout does not match the pinned commit identity")

    archive = source["archive"]
    temporary = output.parent / f".{output.name}.part"
    temporary.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix="ds5bridge-kernel-archive-") as temporary_name:
        tar_path = Path(temporary_name) / "source.tar"
        with tar_path.open("xb") as handle:
            try:
                subprocess.run(
                    [
                        "git",
                        "-C",
                        str(checkout),
                        "archive",
                        "--format=tar",
                        f"--prefix={archive['root']}/",
                        revision,
                    ],
                    check=True,
                    stdout=handle,
                )
                subprocess.run(
                    [
                        "zstd",
                        "--compress",
                        "--quiet",
                        "--threads=0",
                        "-19",
                        str(tar_path),
                        "-o",
                        str(temporary),
                    ],
                    check=True,
                )
            except (OSError, subprocess.CalledProcessError) as error:
                temporary.unlink(missing_ok=True)
                raise PayloadError("cannot create deterministic kernel source archive") from error
    if temporary.stat().st_size != archive["size"]:
        temporary.unlink(missing_ok=True)
        raise PayloadError("size mismatch for bundled kernel source")
    if sha256_file(temporary) != archive["sha256"]:
        temporary.unlink(missing_ok=True)
        raise PayloadError("sha256 mismatch for bundled kernel source")
    os.chmod(temporary, 0o644)
    os.replace(temporary, output)


def prepare_kernel(
    config_path: Path,
    output: Path,
    offline_dir: Path | None,
    kernel_checkout: Path | None,
) -> None:
    config = load_json(config_path)
    validate_kernel_config(config)
    source = config["source"]
    output.mkdir(parents=True, exist_ok=True)
    archive = source["archive"]
    destination = output / archive["file"]
    if offline_dir is not None:
        local = offline_dir / archive["file"]
        if not local.is_file():
            raise PayloadError(f"offline asset missing: {local}")
        stage_file(local, "", destination, archive["sha256"], archive["size"])
    else:
        if kernel_checkout is None:
            raise PayloadError("pinned ds5bridge-kernel checkout was not found")
        build_source_archive(kernel_checkout, source, destination)
    for obsolete in ("ds5bridge-local-build-plan.json", "ds5bridge-steamos-builder.json"):
        (output / obsolete).unlink(missing_ok=True)


def prepare_runtime(config_path: Path, output: Path, offline_dir: Path | None) -> None:
    config = load_json(config_path)
    archive = config["archive"]
    files = config["files"]
    if (
        config.get("schema") != 1
        or config.get("architecture") != "x86_64-unknown-linux-gnu"
        or config.get("protocol_version") != 20
        or not isinstance(files, dict)
    ):
        raise PayloadError("runtime pin is invalid")
    expected = set(files)
    if expected != {
        "bin/ds5bridge-runtime",
        "lib/libds5bridge_bluez_hook.so",
        "contracts/control-api.v1.json",
    }:
        raise PayloadError("runtime payload file set is invalid")

    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ds5bridge-runtime-payload-") as temporary_name:
        temporary = Path(temporary_name)
        archive_path = temporary / archive["file"]
        local = None if offline_dir is None else offline_dir / archive["file"]
        if local is not None and not local.is_file():
            raise PayloadError(f"offline asset missing: {local}")
        stage_file(
            local,
            release_url(config["repository"], config["release_tag"], archive["file"]),
            archive_path,
            archive["sha256"],
            archive["size"],
        )
        root = archive["root"]
        wanted = {f"{root}/{relative}": relative for relative in expected}
        found: set[str] = set()
        with tarfile.open(archive_path, mode="r:gz") as source:
            for member in source.getmembers():
                if member.name in {root, f"{root}/bin", f"{root}/lib", f"{root}/contracts"}:
                    if not member.isdir():
                        raise PayloadError(f"runtime archive directory is invalid: {member.name}")
                    continue
                relative = wanted.get(member.name)
                if relative is None:
                    continue
                if not member.isfile() or member.issym() or member.islnk() or relative in found:
                    raise PayloadError(f"runtime archive member is invalid: {member.name}")
                descriptor = files[relative]
                if member.size != descriptor["size"]:
                    raise PayloadError(f"runtime archive size mismatch: {relative}")
                extracted = source.extractfile(member)
                if extracted is None:
                    raise PayloadError(f"cannot read runtime archive member: {relative}")
                destination = output / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                pending = destination.parent / f".{destination.name}.part"
                try:
                    pending.unlink()
                except FileNotFoundError:
                    pass
                with pending.open("xb") as target:
                    shutil.copyfileobj(extracted, target, length=1024 * 1024)
                    target.flush()
                    os.fsync(target.fileno())
                if sha256_file(pending) != descriptor["sha256"]:
                    pending.unlink(missing_ok=True)
                    raise PayloadError(f"runtime payload sha256 mismatch: {relative}")
                os.chmod(pending, descriptor["mode"])
                os.replace(pending, destination)
                found.add(relative)
        if found != expected:
            missing = ", ".join(sorted(expected - found))
            raise PayloadError(f"runtime archive is missing pinned files: {missing}")

    contract = load_json(output / "contracts/control-api.v1.json")
    if contract.get("protocol_version") != config["protocol_version"]:
        raise PayloadError("runtime control contract version does not match pin")


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare the immutable kernel source payload")
    parser.add_argument("--config", type=Path, default=Path("config/kernel-source.json"))
    parser.add_argument("--output", type=Path, default=Path("payload/kernel"))
    parser.add_argument("--offline-dir", type=Path)
    parser.add_argument("--kernel-checkout", type=Path)
    parser.add_argument("--runtime-config", type=Path, default=Path("config/runtime.json"))
    parser.add_argument("--runtime-output", type=Path, default=Path("payload/runtime"))
    parser.add_argument("--runtime-offline-dir", type=Path)
    arguments = parser.parse_args()
    try:
        prepare_kernel(
            arguments.config,
            arguments.output,
            arguments.offline_dir,
            arguments.kernel_checkout or default_kernel_checkout(),
        )
        prepare_runtime(
            arguments.runtime_config,
            arguments.runtime_output,
            arguments.runtime_offline_dir,
        )
    except (OSError, KeyError, ValueError, json.JSONDecodeError, PayloadError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
