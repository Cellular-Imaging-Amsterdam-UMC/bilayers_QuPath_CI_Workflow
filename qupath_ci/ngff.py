"""Assemble QuPath's per-image exports as a single portable OME-Zarr v0.4 store."""

from __future__ import annotations

from copy import deepcopy
from itertools import product
import json
from math import prod
from pathlib import Path
import shutil
import tempfile

import numpy as np
from numcodecs import Blosc
import zarr

from .bundle import member_path


MAX_BYTES = 64 * 1024**2
LAYERS = ("annotations", "detections")


def _child(root, path):
    child = root / member_path(path)
    if not child.resolve().is_relative_to(root.resolve()) or path.startswith("."):
        raise ValueError(f"Unsafe NGFF path {path!r}")
    return child


def _read(group):
    if not (group / ".zgroup").is_file() or not (group / ".zattrs").is_file():
        raise ValueError(f"Expected an OME-Zarr 0.4 group (Zarr v2) at {group}")
    return json.loads((group / ".zattrs").read_text(encoding="utf-8-sig"))


def _group(directory, metadata=None):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / ".zgroup").write_text('{"zarr_format":2}', encoding="utf-8")
    if metadata is not None:
        (directory / ".zattrs").write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")


def _sidecars(source, target):
    for name in ("OME/METADATA.ome.xml", "ci-timepoints.json"):
        if (source / name).is_file():
            if name.startswith("OME/"):
                _group(target / "OME")
            shutil.copyfile(source / name, target / name)


def _chunks(axes, shape, dtype, preferred=None):
    """Keep frames separate. Pack a whole small field or a bounded tile."""
    small = max(shape[-2:]) <= 2048
    # Keep efficient, already tiled slides. Pack small fields across channels.
    if not small and preferred and min(preferred[-2:]) >= 1024 and prod(preferred) * dtype.itemsize <= MAX_BYTES:
        return tuple(1 if axis == "t" else min(size, step)
                     for axis, size, step in zip(axes, shape, preferred))
    chunks = dict(zip(axes, shape))
    for axis in "yx":
        chunks[axis] = min(chunks[axis], 2048 if small else 1024)
    if "t" in chunks:
        chunks["t"] = 1
    for axis in "zc":
        if axis in chunks:
            plane_bytes = prod(chunks.values()) // chunks[axis] * dtype.itemsize
            chunks[axis] = max(1, min(chunks[axis], MAX_BYTES // plane_bytes))
    while prod(chunks.values()) * dtype.itemsize > MAX_BYTES:
        axis = max("yx", key=chunks.get)
        chunks[axis] = (chunks[axis] + 1) // 2
    return tuple(chunks.values())


def _create(group, axes, spec, shape, dtype, preferred=None):
    path = _child(group, spec["path"])
    result = zarr.create_array(
        str(path), shape=shape, dtype=dtype,
        chunks=_chunks(axes, shape, dtype, preferred), zarr_format=2,
        compressors=Blosc(cname="zstd", clevel=3, shuffle=Blosc.SHUFFLE),
        chunk_key_encoding={"name": "v2", "separator": "."},
        config={"write_empty_chunks": True},
    )
    # Empty array attributes are optional in v2. Save one small file per
    # resolution per layer, without removing any group metadata.
    attrs = path / ".zattrs"
    if attrs.is_file() and attrs.read_bytes() == b"{}":
        attrs.unlink()
    return result


def _blocks(array):
    for starts in product(*(range(0, n, k) for n, k in zip(array.shape, array.chunks))):
        yield tuple(slice(i, min(i + k, n)) for i, k, n in zip(starts, array.chunks, array.shape))


class _Image:
    def __init__(self, group: Path):
        self.group = group
        self.meta = _read(self.group)
        scales = self.meta.get("multiscales", [])
        if len(scales) != 1 or scales[0].get("version") != "0.4":
            raise ValueError(f"Expected one NGFF 0.4 multiscale image at {self.group}")
        self.ms = scales[0]
        self.axes = "".join(a["name"] for a in self.ms["axes"])
        if not self.axes.endswith("yx") or "".join(a for a in "tczyx" if a in self.axes) != self.axes:
            raise ValueError(f"Unsupported image axes {self.axes!r}")
        self.array = self.level(self.ms["datasets"][0])
        self.sizes = dict(zip(self.axes, self.array.shape))

    def level(self, dataset):
        path = _child(self.group, dataset["path"])
        if not (path / ".zarray").is_file():
            raise ValueError(f"Missing NGFF dataset at {path}")
        array = zarr.open_array(str(path), mode="r")
        if array.ndim != len(self.axes) or any(n <= 0 for n in array.shape) or array.dtype.kind not in "iuf":
            raise ValueError(f"Unsupported shape or pixel type at {path}")
        return array

    def check_grid(self, axes, shape):
        sizes = dict(zip(axes, shape))
        if any(self.sizes.get(k, 1) != sizes.get(k, 1) for k in "tczyx"):
            raise ValueError(f"Image grid mismatch at {self.group}: {self.axes} {self.array.shape} vs {axes} {shape}")

    def copy_to(self, dst, axes, compare=None):
        """Restore singleton dimensions that QuPath's OMEZarrWriter omits."""
        self.check_grid(axes, dst.shape)
        same = compare is not None and compare.dtype == dst.dtype
        for block in _blocks(dst):
            selection = dict(zip(axes, block))
            raw = self.array[tuple(selection.get(a, slice(0, 1)) for a in self.axes)]
            values = raw.reshape(tuple(s.stop - s.start for s in block))
            dst[block] = values
            if same and compare is not self.array:
                same = np.array_equal(compare[block], values, equal_nan=True)
        return bool(same)


def _next_level(previous, index):
    spec = deepcopy(previous)
    spec["path"] = ("s" if previous["path"].startswith("s") else "") + str(index)
    transforms = spec["coordinateTransformations"]
    scale = next(x["scale"] for x in transforms if x["type"] == "scale")
    offset = next((x["translation"] for x in transforms if x["type"] == "translation"), None)
    if offset is None:
        offset = [0.0] * len(scale)
        transforms.append({"type": "translation", "translation": offset})
    for i in (-2, -1):
        offset[i] += scale[i] / 2
        scale[i] *= 2
    return spec


def _downsample(src, dst):
    for block in _blocks(dst):
        area = tuple(slice(2 * s.start, 2 * s.stop) for s in block[-2:])
        raw = src[block[:-2] + area]
        if any(n % 2 for n in raw.shape[-2:]):
            raw = np.pad(raw, [(0, 0)] * (raw.ndim - 2) + [(0, n % 2) for n in raw.shape[-2:]], mode="edge")
        height, width = raw.shape[-2:]
        values = raw.reshape(*raw.shape[:-2], height // 2, 2, width // 2, 2).mean(axis=(-3, -1))
        if dst.dtype.kind in "iu":
            values = np.rint(values)
        dst[block] = values.astype(dst.dtype, copy=False)


def _pyramid(target, grid, first, plate, same):
    """Use original overviews only after exact full-resolution comparison."""
    specs = grid.ms["datasets"]
    pyramid = [(specs[0], first)]
    while True:
        spec, prev = pyramid[-1]
        height, width = prev.shape[-2:]
        # For HCS the overview should fit a small plate browser tile.
        if min(height, width) < 2 or max(height, width) <= 256:
            break
        index = len(pyramid)
        if not plate and max(height, width) <= 1024 and index >= len(specs):
            break
        if same and index < len(specs):
            spec = specs[index]
            source = grid.level(spec)
            if (source.shape[:-2] != prev.shape[:-2] or source.dtype != first.dtype
                    or max(source.shape[-2:]) >= max(height, width)):
                raise ValueError(f"Invalid pyramid at {grid.group}")
            level = _create(target, grid.axes, spec, source.shape, first.dtype, source.chunks)
            if source.attrs:
                level.attrs.update(source.attrs.asdict())
            for block in _blocks(level):
                level[block] = source[block]
        else:
            if not plate and index == 1 and max(height, width) <= 2048 and len(specs) == 1:
                break
            if plate and index >= 4 and max(height, width) <= 1024:
                break
            spec = _next_level(spec, index)
            shape = prev.shape[:-2] + ((height + 1) // 2, (width + 1) // 2)
            level = _create(target, grid.axes, spec, shape, first.dtype)
            _downsample(prev, level)
        pyramid.append((spec, level))
    return pyramid


def _xy_grid(dataset):
    transforms = dataset["coordinateTransformations"]
    scale = next(x["scale"] for x in transforms if x["type"] == "scale")
    offset = next((x["translation"] for x in transforms if x["type"] == "translation"), [0, 0])
    return np.asarray(scale[-2:]), np.asarray(offset[-2:])


def _sample_ids(previous, dataset, array):
    """Map XY pixel centres through the two datasets' physical transforms."""
    prev_spec, src = previous
    old_scale, old_offset = _xy_grid(prev_spec)
    scale, offset = _xy_grid(dataset)
    step = scale / old_scale
    start = (offset - old_offset) / old_scale
    for block in _blocks(array):
        indices = []
        for i, s in enumerate(block[-2:]):
            coords = np.arange(s.start, s.stop) * step[i] + start[i]
            # At exact half-pixel ties pick the lower index consistently.
            nearest = np.ceil(coords - 0.5 - 1e-9).astype(np.intp)
            indices.append(nearest.clip(0, src.shape[-2+i] - 1))
        array[block] = src.oindex[block[:-2] + tuple(indices)]


def _labels(folder, target, key, ms, axes, pyramid):
    nested = folder / "image.ome.zarr" / "labels" / key
    path = nested if nested.exists() else folder / f"{key}.ome.zarr"
    info = {"version": "0.4"}
    if path.exists():
        layer = _Image(path)
        dtype = layer.array.dtype
        if dtype.kind not in "ui":
            raise ValueError(f"Expected integer instance labels at {path}")
        info.update(layer.meta.get("image-label", {}))
    else:
        # ProjectExport omits an entire requested label group for an empty field.
        if (folder / f"{key}-label-index.csv").exists():
            raise ValueError(f"Missing exported label array for {key} at {folder}")
        layer = None
        dtype = np.dtype("uint8")
    info["source"] = {"image": "../../"}
    group = target / "labels" / key
    spec = {name: ms[name] for name in ("axes", "datasets", "version", "coordinateTransformations") if name in ms}
    _group(group, {"multiscales": [dict(spec, name=key)], "image-label": info})
    previous = None
    for dataset, image in pyramid:
        shape = tuple(1 if k == "c" else n for k, n in zip(axes, image.shape))
        array = _create(group, axes, dataset, shape, dtype)
        if layer is None:
            for block in _blocks(array):
                array[block] = 0
        elif previous is None:
            layer.copy_to(array, axes)
        else:
            _sample_ids(previous, dataset, array)
        previous = dataset, array
    return layer is None


def _write_field(source, folder, target, labels, expect_images, preserve_grid, plate):
    original = _Image(source)
    if not folder.is_dir():
        raise ValueError(f"Missing QuPath export folder {folder}")
    export = _Image(folder / "image.ome.zarr") if expect_images else original
    grid = original if preserve_grid else export
    first = _create(target, grid.axes, grid.ms["datasets"][0], grid.array.shape,
                    export.array.dtype, grid.array.chunks)
    same = export.copy_to(first, grid.axes, original.array if preserve_grid else None)
    if same and original.array.attrs:
        first.attrs.update(original.array.attrs.asdict())
    pyramid = _pyramid(target, grid, first, plate, same)
    attrs = {**grid.meta, **export.meta}
    attrs.pop("labels", None)
    ms = deepcopy(grid.ms)
    ms["datasets"] = [s for s, _ in pyramid]
    if not same:
        ms.pop("type", None)
        ms.pop("metadata", None)
        if "name" in export.ms:
            ms["name"] = export.ms["name"]
    elif "omero" in original.meta:
        attrs["omero"] = original.meta["omero"]
    attrs["multiscales"] = [ms]
    _group(target, attrs)
    _sidecars(export.group, target)
    if same:
        _sidecars(source, target)
    if labels:
        _group(target / "labels", {"labels": list(labels)})
    empty = [k for k in labels if _labels(folder, target, k, ms, grid.axes, pyramid)]
    return same, empty


def _plate_groups(source, attrs, root, fields):
    """Keep row/column coordinates and acquisition IDs, filtering only the chosen fields."""
    plate = attrs["plate"]
    if plate.get("version") != "0.4":
        raise ValueError("Expected a Zarr v2 OME-NGFF 0.4 plate")
    wells, selected, maximum = [], [], 0
    complete = True
    for well in plate["wells"]:
        base = well["path"]
        row = plate["rows"][well["rowIndex"]]["name"]
        column = plate["columns"][well["columnIndex"]]["name"]
        if base != f"{row}/{column}":
            raise ValueError(f"Incorrect row/column at well {base}")
        if not any(path.startswith(base + "/") for path in fields):
            complete = False
            continue
        meta = _read(_child(source, base))
        images = meta["well"]["images"]
        chosen = [f for f in images if base + "/" + f["path"] in fields]
        complete &= len(chosen) == len(images)
        if chosen:
            meta["well"]["images"] = chosen
            maximum = max(maximum, len(chosen))
            selected.extend(base + "/" + f["path"] for f in chosen)
            wells.append(well)
            _group(_child(root, row))
            _group(_child(root, base), meta)
    if set(selected) != set(fields) or len(selected) != len(fields):
        raise ValueError("Export fields do not match unique NGFF well image paths")
    plate["wells"] = wells
    plate["field_count"] = maximum
    _group(root, attrs)
    return complete


def export_ngff(source: Path, fields: dict[str, Path], destination: Path, *,
                labels=(), expect_images=True, preserve_grid=True) -> dict:
    """Package one successful EXPORT step. Each value is a QuPath ProjectExport folder.

    Keys are NGFF field paths such as 'B/2/0' or '' for a single image. Callers
    must validate the QuPath summary and counts first. A requested layer omitted
    by QuPath on an empty field becomes an explicit all-background mask.
    """
    source, destination = Path(source).resolve(), Path(destination).absolute()
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    if destination.resolve().is_relative_to(source):
        raise ValueError("The output must be outside the source store")
    if not fields or any(k not in LAYERS for k in labels):
        raise ValueError("Expected image exports and only annotation/detection labels")
    if not expect_images and not preserve_grid:
        raise ValueError("Export images together with labels when the image grid changes")
    attrs = _read(source)
    plate = "plate" in attrs
    if not plate and list(fields) not in ([""], ["."]):
        raise ValueError("A single image requires exactly one root export")
    if plate:
        for path in fields:
            _child(source, path)
    folders = [Path(p).resolve() for p in fields.values()]
    if len(set(folders)) != len(folders):
        raise ValueError("QuPath field exports must be distinct")
    if not labels:
        labels = [k for k in LAYERS if any((f / "image.ome.zarr" / "labels" / k).is_dir()
                                         or (f / f"{k}.ome.zarr").is_dir() for f in folders)]
    labels = list(dict.fromkeys(labels))
    if not expect_images and not labels:
        raise ValueError("No intensity or label output selected")
    destination.parent.mkdir(parents=True, exist_ok=True)
    unchanged = 0
    empty = {k: 0 for k in labels}
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        target = Path(tmp) / "output.ome.zarr"
        complete = _plate_groups(source, attrs, target, fields) if plate else True
        for path, folder in zip(fields, folders):
            image = _child(source, path) if plate else source
            result = _child(target, path) if plate else target
            same, blank = _write_field(image, folder, result, labels, expect_images, preserve_grid, plate)
            unchanged += int(same)
            for key in blank:
                empty[key] += 1
        if plate and complete and unchanged == len(fields):
            # A plate-wide OME-XML can reference fields not present in a subset.
            _sidecars(source, target)
        target.rename(destination)
    return {"images": len(fields), "plate": plate, "labels": labels, "emptyLabels": empty,
            "unchangedImages": unchanged, "sourceParent": not expect_images}
