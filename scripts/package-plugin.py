#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
REQUIRED = (
    Path("main.py"),
    Path("plugin.json"),
    Path("package.json"),
    Path("LICENSE"),
    Path("README.md"),
    Path("dist/index.js"),
    Path("config/kernel-source.json"),
    Path("config/runtime.json"),
    Path("payload/kernel/ds5bridge-kernel-source.tar.zst"),
    Path("payload/kernel/ds5bridge-local-build-plan.json"),
    Path("payload/kernel/ds5bridge-steamos-builder.json"),
    Path("payload/runtime/bin/ds5bridge-runtime"),
    Path("payload/runtime/lib/libds5bridge_bluez_hook.so"),
    Path("payload/runtime/contracts/control-api.v1.json"),
)


def files() -> list[Path]:
    values = list(REQUIRED)
    values.extend(
        path.relative_to(ROOT)
        for path in sorted((ROOT / "py_modules").rglob("*.py"))
        if "__pycache__" not in path.parts
    )
    missing = [str(path) for path in values if not (ROOT / path).is_file()]
    if missing:
        raise SystemExit(f"package inputs missing: {', '.join(missing)}")
    return sorted(set(values), key=str)


def main() -> int:
    package = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    output = ROOT / "out" / f"ds5bridge-steamos-{package['version']}.zip"
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(".zip.part")
    try:
        temporary.unlink()
    except FileNotFoundError:
        pass
    with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for relative in files():
            source = ROOT / relative
            archived = Path("ds5bridge") / relative
            info = zipfile.ZipInfo(str(archived), date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            mode = 0o755 if relative == Path("payload/runtime/bin/ds5bridge-runtime") else 0o644
            info.external_attr = (mode & 0xFFFF) << 16
            archive.writestr(info, source.read_bytes())
    with zipfile.ZipFile(temporary) as archive:
        names = archive.namelist()
        if not names or any(not name.startswith("ds5bridge/") for name in names):
            raise SystemExit("Decky archive must contain exactly one ds5bridge directory")
        if "ds5bridge/plugin.json" not in names or "ds5bridge/package.json" not in names:
            raise SystemExit("Decky archive is missing its Loader manifests")
    os.replace(temporary, output)
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
