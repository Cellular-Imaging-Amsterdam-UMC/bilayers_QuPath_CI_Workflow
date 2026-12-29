"""Materialise only explicitly exported rasters/measurements and final analysis results."""

from collections import defaultdict
import json
from pathlib import Path
import re
import shutil
import zipfile

from .bundle import member_path


def name(value):
    return re.sub(r"[^a-zA-Z0-9._-]+", "-", value).strip("-.")[:115] or "result"


def _copy(stream, dest):
    with dest.open("xb") as out:
        shutil.copyfileobj(stream, out, length=1024**2)


def _local(root, relative):
    file = root / member_path(relative)
    if not file.resolve(strict=True).is_relative_to(root.resolve()) or file.is_symlink():
        raise ValueError("Invalid output file reference")
    return file


def _results(step, path, final):
    # Only the result manifest is authoritative. Never copy input snapshots, request files,
    # credentials, the analysis ZIP, stdout or previews into the result directory.
    prefix = step["id"]
    saved = step["kind"] == "SAVE_RESULTS"
    if saved:
        path = path / "results"
        manifest = json.loads((path / "results.json").read_bytes())
        items = [item for section in manifest["analyses"] for item in section["items"]]
    else:
        archive = path / ("confluence.zip" if step["kind"] == "CONFLUENCE" else "analysis.zip")
        if not archive.exists() and step["kind"] in {"TRACKASTRA", "CONFLUENCE"}:
            return
        with zipfile.ZipFile(archive) as source:
            items = json.loads(source.read("run.json"))["artifacts"]
    for i, item in enumerate(items, 1):
        if item.get("error"):
            raise ValueError(f"{prefix}: {item['error']}")
        relative = item["path"]
        filename = member_path(relative)
        ext = filename.suffix.lower()
        if ext not in (".csv", ".png", ".tsv"):
            continue
        dest = final / f"{prefix}-{i:03d}-{name(item.get('title') or filename.stem)}{ext}"
        if saved:
            with _local(path, relative).open("rb") as stream:
                _copy(stream, dest)
        elif filename.parts[0] == "results":
            with zipfile.ZipFile(archive) as source, source.open(relative) as stream:
                _copy(stream, dest)
        else:
            raise ValueError("Invalid result path")


def _grid(graph, ident):
    parents = {ident}
    for _ in graph["steps"]:
        extra = {link["source"] for link in graph["links"] if link["target"] in parents}
        if extra <= parents:
            break
        parents.update(extra)
    for step in graph["steps"]:
        if step["id"] not in parents or step.get("bypass"):
            continue
        settings = step["settings"]
        if (step["kind"] in ("CALIBRATION", "UNMIX", "IMAGE_PREPARATION", "DRIFT_CORRECTION")
                or settings.get("maxZ")):
            return False
    return True


def _export(graph, ident, folder, final, status, stores, plate):
    info = json.loads((folder / "summary.json").read_bytes())
    if info["state"] != "Finished":
        raise RuntimeError(f"Incomplete export {ident}")
    opts = info["options"]
    labels = [tag for tag, flag in (("annotations", "annotations"), ("detections", "detectionLabels"))
              if opts.get(flag)]
    rows = status["exports"][ident]
    if not plate and len(stores) != len(status["sources"]):
        raise ValueError("Source image count changed")
    by_id = {row["id"]: stores[0 if plate else i] for i, row in enumerate(status["sources"])}
    grouped = defaultdict(dict)
    for number, (row, record) in enumerate(zip(rows, info["images"], strict=True), 1):
        if record["status"] != "Finished" or row["id"] != record["imageId"]:
            raise ValueError("Source and export identifiers disagree")
        source = by_id[row["sourceId"]]
        field = row["field"] if plate else ""
        if plate and not field:
            raise ValueError("Missing HCS field identifier")
        if field in grouped[source]:
            raise ValueError("Multiple outputs for a field. Use one Export step per processing branch.")
        sub, = folder.glob(f"{number:04d}-*")
        if not sub.resolve().is_relative_to(folder.resolve()):
            raise ValueError("Invalid export location")
        grouped[source][field] = sub
        for label in labels:
            if record[label[:-1] + "Count"] and not any(p.is_dir() for p in (
                    sub / f"{label}.ome.zarr", sub / "image.ome.zarr" / "labels" / label)):
                raise ValueError(f"Missing {label} label layer")
        for file in record["files"]:
            if file.lower().endswith(".csv"):
                csv = _local(folder, file)
                base = name(field or source.name.removesuffix(".ome.zarr"))
                with csv.open("rb") as stream:
                    _copy(stream, final / f"{base}-{ident}-{number:04d}-{name(csv.name)}")
    if opts.get("images") or labels:
        from .ngff import export_ngff
        for source, fields in grouped.items():
            stem = name(re.sub(r"(?i)(\.ome)?\.zarr$", "", source.name))
            dest = final / f"{stem}__{ident}.ome.zarr"
            result = export_ngff(source, fields, dest, labels=labels, expect_images=opts.get("images", False),
                                 preserve_grid=_grid(graph, ident))
            print(dest.name, json.dumps(result), flush=True)


def collect(graph, status, stores, plate, run, final):
    active = {step["id"] for step in graph["steps"] if not step.get("bypass")}
    consumed = {link["source"] for link in graph["links"] if link["target"] in active}
    for step in graph["steps"]:
        if step.get("bypass"):
            continue
        ident, kind = step["id"], step["kind"]
        folder = run / ident
        if folder.is_symlink():
            raise ValueError("Linked output folders are not supported")
        if kind == "EXPORT":
            _export(graph, ident, folder, final, status, stores, plate)
        elif kind == "SAVE_RESULTS" or (ident not in consumed and kind in {
                "ANALYSIS", "INTERACTIVE_ANALYSIS", "PLATE_ANALYSIS", "TRACK_ANALYSIS",
                "COMPARE_SEGMENTATIONS", "CONFLUENCE", "TRACKASTRA"}):
            _results(step, folder, final)
        elif kind == "HCS_PLATE_QUALITY" and ident not in consumed:
            for file in folder.glob("*.csv"):
                with _local(folder, file.name).open("rb") as stream:
                    _copy(stream, final / f"{ident}-{name(file.name)}")
