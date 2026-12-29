"""Validate and stage a CI Workflow package. No executable is taken from the ZIP."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import zipfile

STEPS = {
    "INPUT", "HCS_PLATE", "HCS_PLATE_QUALITY", "CALIBRATION", "IMAGE_CHECK",
    "IMAGE_PREPARATION", "DRIFT_CORRECTION", "UNMIX", "DENOISE", "DECONVOLVE",
    "WATERSHED", "SEGMENTATION", "PIXELS", "OBJECT_CLASSIFIER", "FILTER_OBJECTS",
    "TRACKASTRA", "MEASURE_FRAMES", "MEASURE_OBJECTS", "EXTRA_MEASUREMENTS",
    "GROOVY", "ANALYSIS", "INTERACTIVE_ANALYSIS", "CONFLUENCE", "PLATE_ANALYSIS",
    "TRACK_ANALYSIS", "COMPARE_SEGMENTATIONS", "EXPORT", "SAVE_RESULTS",
}
LIMIT = 16 * 1024**3
ID = re.compile(r"[a-zA-Z0-9_-]{1,60}")


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for buf in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(buf)
    return h.hexdigest()


def member_path(name: str) -> Path:
    parts = name.split("/")
    if not name or any(k in {"", ".", ".."} or k.endswith((".", " ")) for k in parts):
        raise ValueError(f"Invalid relative path: {name!r}")
    if any(c in name for c in "\\:\0") or PurePosixPath(name).is_absolute():
        raise ValueError(f"Expected a relative ZIP member: {name!r}")
    if any(re.fullmatch(r"(?i)(?:con|prn|aux|nul|com\d|lpt\d)(?:\..*)?", k) for k in parts):
        raise ValueError("Reserved file name")
    return Path(*parts)


def _unique(items):
    data = {}
    for key, value in items:
        if key in data:
            raise ValueError("Duplicate key in workflow JSON")
        data[key] = value
    return data


def _json(data: bytes):
    def invalid(value):
        raise ValueError(f"Invalid JSON number {value}")
    return json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique, parse_constant=invalid)


def _check_graph(graph: dict, mode: str) -> bool:
    if graph.get("version") != 1 or not graph.get("steps") or not isinstance(graph.get("links"), list):
        raise ValueError("Invalid CI Workflow graph. Export a fresh Bilayers package.")
    seen = set()
    sources = []
    code = False
    for step in graph["steps"]:
        ident = step["id"]
        if not isinstance(ident, str) or not ID.fullmatch(ident) or ident.casefold() in seen:
            raise ValueError("Invalid or duplicate step identifier")
        seen.add(ident.casefold())
        member_path(ident)
        kind = step["kind"]
        if kind not in STEPS:
            raise ValueError(f"Step {kind!r} cannot be run here. BIOMERO owns result import.")
        if kind in {"INPUT", "HCS_PLATE"}:
            sources.append(kind)
        if kind in {"GROOVY", "ANALYSIS"} and not step.get("bypass"):
            code = True
        settings = step.setdefault("settings", {})
        if not isinstance(settings, dict):
            raise ValueError("Step settings must be an object")
        # Never use an interpreter, source location or saved project choice from a workstation.
        if "python" in settings:
            settings["python"] = ""
        for key in ("pythonPath", "interpreter", "rscript", "executable",
                    "outputDirectory", "outputFolder", "projectImages", "platePaths", "platePath"):
            settings.pop(key, None)
        settings.pop("keepOutputInProject", None)
        if kind in {"HCS_PLATE", "DRIFT_CORRECTION", "DENOISE", "DECONVOLVE", "UNMIX", "IMAGE_PREPARATION"}:
            settings["keepOutputInProject"] = False
        for key in ("model", "weights", "classifierFile"):
            value = settings.get(key)
            if not isinstance(value, str) or not value:
                continue
            if "/" in value:
                member_path(value)
                if not value.startswith(("assets/", "classifiers/", "models/")):
                    raise ValueError(f"Use packaged assets for {ident}.{key}")
            elif "\\" in value or ":" in value or value in {".", ".."}:
                raise ValueError(f"Nonportable path in {ident}.{key}")
    if sources != [{"images": "INPUT", "plate": "HCS_PLATE"}.get(mode)]:
        raise ValueError("Package must have a single Project images or HCS Plate source")
    return code


def unpack(package: Path, folder: Path, trusted: bool = False) -> tuple[dict, str, bool]:
    """Only extract the checksummed members to a fresh directory, streaming model weights."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    with zipfile.ZipFile(package) as archive:
        members = archive.infolist()
        if len(members) > 20000 or sum(item.file_size for item in members) > LIMIT:
            raise ValueError("Workflow exceeds the package size or file-count limit")
        names = set()
        for item in members:
            member_path(item.filename)
            key = item.filename.casefold()
            if key in names or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG):
                raise ValueError("Duplicate or non-regular member in ZIP")
            names.add(key)
            if item.flag_bits & 1:
                raise ValueError("Encrypted packages are not supported")
        for name, limit in (("manifest.json", 8 * 1024**2), ("workflow.json", 1024**2)):
            if name not in archive.namelist() or archive.getinfo(name).file_size > limit:
                raise ValueError(f"Missing or oversized {name}")
        meta = _json(archive.read("manifest.json"))
        if (meta.get("format"), meta.get("version"), meta.get("workflow")) != (
                "qupath-ci-workflow", 1, "workflow.json"):
            raise ValueError("Not a supported CI Workflow bundle")
        mode = meta["input"]
        graph = _json(archive.read("workflow.json"))
        code = _check_graph(graph, mode)
        expected = {item["path"]: item for item in meta["assets"]}
        if len(expected) != len(meta["assets"]) or set(expected) != set(archive.namelist()) - {"manifest.json"}:
            raise ValueError("The manifest must cover every file exactly once")
        for name in expected:
            if name != "workflow.json" and not name.startswith(("assets/", "classifiers/")):
                raise ValueError("Unexpected asset in bundle")
        # Checksums detect damaged files. They do not authenticate the submitter.
        if (code or meta.get("scripts") or len(expected) > 1) and not trusted:
            raise ValueError("Scripts, classifiers and packaged models need approval of this exact ZIP. "
                             "Use --trust-workflow locally after reviewing it, or ask the operator to allow its SHA-256.")
        for name, asset in expected.items():
            dest = folder / member_path(name)
            item = archive.getinfo(name)
            if not isinstance(asset["size"], int) or asset["size"] != item.file_size:
                raise ValueError(f"Incorrect size for {name}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            h = hashlib.sha256()
            with dest.open("xb") as out, archive.open(item) as source:
                written = 0
                for buf in iter(lambda: source.read(1024 * 1024), b""):
                    written += len(buf)
                    if written > item.file_size:
                        raise ValueError("Unexpected uncompressed size")
                    out.write(buf)
                    h.update(buf)
            if written != item.file_size or h.hexdigest() != asset["sha256"].lower():
                raise ValueError(f"Checksum mismatch for {name}")
    return graph, mode, code


def approved(path: Path) -> bool:
    """An operator may supply a digest list as an environment variable or read-only policy file."""
    entries = os.environ.get("QUPATH_CI_TRUSTED_SHA256", "").split()
    policy = Path(os.environ.get("QUPATH_CI_POLICY", "/etc/qupath-ci/approved.sha256"))
    if policy.is_file():
        for line in policy.read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.lstrip().startswith("#"):
                entries.append(line.split()[0])
    return bool(entries) and digest(path) in entries
