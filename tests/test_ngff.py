"""Tiny v0.4 fixtures modelling QuPath ProjectExport's singleton-axis handling."""

import json
from pathlib import Path
import tempfile
import unittest

import numpy as np
import zarr

from qupath_ci.ngff import MAX_BYTES, _chunks, export_ngff


def group(path, **metadata):
    g = zarr.open_group(str(path), mode="w-", zarr_format=2)
    g.attrs.update(metadata)
    return g


def image(path, values, names="tczyx", *, prefix="s", preview=False, scale=0.25):
    axes = [{"name": a, "type": {"t": "time", "c": "channel"}.get(a, "space")} for a in names]
    levels = []
    g = group(path)
    for i in range(2 if preview else 1):
        key = prefix + str(i)
        data = values[..., ::2**i, ::2**i]
        g.create_array(key, data=np.ascontiguousarray(data), chunks=(1,) * (len(names) - 2) + (100, 100))
        pixel_sizes = [1] * (len(names) - 2) + [scale * 2**i] * 2
        levels.append(dict(path=key, coordinateTransformations=[dict(type="scale", scale=pixel_sizes)]))
    g.attrs["multiscales"] = [dict(version="0.4", axes=axes, datasets=levels)]
    return g


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


class TestNgff(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "source.ome.zarr"
        self.dest = self.root / "result.ome.zarr"
        self.folder = self.root / "0001-Image"
        self.folder.mkdir()
        self.out = self.folder / "image.ome.zarr"
        self.data = np.arange(2 * 319 * 301, dtype="uint16").reshape(1, 2, 1, 319, 301)

    def test_roundtrip_and_instance_labels(self):
        source = image(self.source, self.data, preview=True)
        source["s0"].attrs["_ARRAY_DIMENSIONS"] = list("tczyx")
        source.attrs["omero"] = {"channels": [{"label": "DAPI"}, {"label": "FITC"}]}
        source.attrs["microscope"] = {"objective": "40x"}
        (self.source / "ro-crate-metadata.json").write_text("{}")
        image(self.out, self.data[0, :, 0], "cyx", prefix="")
        ids = np.where(self.data[0, 0, 0] % 2, 255, 66001).astype("uint32")
        image(self.out / "labels" / "annotations", ids, "yx", prefix="")
        info = export_ngff(self.source, {"": self.folder}, self.dest)
        self.assertEqual(info["unchangedImages"], 1)
        self.assertFalse((self.dest / "ro-crate-metadata.json").exists())
        result = zarr.open_group(str(self.dest), mode="r")
        self.assertEqual(result.attrs.asdict(), source.attrs.asdict())
        self.assertEqual(result["s0"].chunks, self.data.shape)
        self.assertEqual(result["s0"].attrs["_ARRAY_DIMENSIONS"], list("tczyx"))
        self.assertEqual(result["labels"].attrs["labels"], ["annotations"])
        layer = result["labels/annotations"]
        self.assertEqual(layer.attrs["image-label"]["source"]["image"], "../../")
        for key in ["s0", "s1"]:
            np.testing.assert_array_equal(result[key][:], source[key][:])
            self.assertEqual(layer[key].dtype, ids.dtype)
            self.assertLessEqual(set(np.unique(layer[key][:])), {255, 66001})
        np.testing.assert_array_equal(layer["s0"][0, 0, 0], ids)
        np.testing.assert_array_equal(layer["s1"][0, 0, 0], ids[::2, ::2])
        metadata = read(self.dest / "s0" / ".zarray")
        self.assertEqual(metadata["compressor"]["cname"], "zstd")
        self.assertEqual(metadata["dimension_separator"], ".")

    def test_plate_subset_with_labels_only_and_empty_fields(self):
        wells = [dict(path="A/1", rowIndex=0, columnIndex=0), dict(path="B/2", rowIndex=1, columnIndex=1)]
        group(self.source, plate=dict(version="0.4", rows=[{"name": "A"}, {"name": "B"}],
                                      columns=[{"name": "1"}, {"name": "2"}], wells=wells, field_count=3))
        well = self.source / "B/2"
        group(well, well=dict(version="0.4", images=[dict(path=str(i), acquisition=7) for i in range(3)]))
        (self.source / "OME").mkdir()
        (self.source / "OME/METADATA.ome.xml").write_text("<OME/>")
        for key in ("1", "2"):
            image(well / key, self.data)
        ids = self.data[0, 0, 0]
        image(self.folder / "detections.ome.zarr", ids, "yx", prefix="")
        empty = self.root / "0002-empty"
        empty.mkdir()
        info = export_ngff(self.source, {"B/2/1": self.folder, "B/2/2": empty}, self.dest,
                           labels=["detections"], expect_images=False)
        self.assertEqual(info["emptyLabels"], {"detections": 1})
        self.assertFalse((self.dest / "OME/METADATA.ome.xml").exists())
        result = zarr.open_group(str(self.dest), mode="r")
        self.assertEqual(result.attrs["plate"]["wells"], wells[1:])
        self.assertEqual(result.attrs["plate"]["field_count"], 2)
        self.assertEqual(result["B/2"].attrs["well"]["images"],
                         [dict(path="1", acquisition=7), dict(path="2", acquisition=7)])
        for key in ("1", "2"):
            node = result["B/2/" + key]
            np.testing.assert_array_equal(node["s0"][:], self.data)
            layer = node["labels/detections"]
            np.testing.assert_array_equal(layer["s0"][0, 0, 0], ids if key == "1" else np.zeros_like(ids))
            self.assertEqual(layer["s1"].shape, (1, 1, 1, 160, 151))
            if key == "1":
                np.testing.assert_array_equal(layer["s1"][0, 0, 0], ids[::2, ::2])
            self.assertEqual(layer.attrs["multiscales"][0]["datasets"], node.attrs["multiscales"][0]["datasets"])

    def test_changed_pixels_never_use_source_overview(self):
        image(self.source, self.data, preview=True)
        values = np.full((2, 319, 301), 0.125, dtype="float32")
        values[:, -1, -1] = 0.75
        image(self.out, values, "cyx", prefix="")
        info = export_ngff(self.source, {".": self.folder}, self.dest)
        self.assertEqual(info["unchangedImages"], 0)
        result = zarr.open_group(str(self.dest), mode="r")
        np.testing.assert_array_equal(result["s0"][0, :, 0], values)
        self.assertEqual(result["s1"].dtype, values.dtype)
        self.assertEqual(result["s1"][0, 0, 0, 0, 0], 0.125)
        self.assertEqual(result["s1"][0, 0, 0, -1, -1], 0.75)

    def test_changed_grid_uses_qupath_metadata_and_rejects_orphan_labels(self):
        image(self.source, self.data)
        crop = self.data[0, 0, 0, :110, :150]
        image(self.out, crop, "yx", scale=0.75, prefix="")
        with self.assertRaisesRegex(ValueError, "grid mismatch"):
            export_ngff(self.source, {"": self.folder}, self.dest)
        with self.assertRaisesRegex(ValueError, "grid changes"):
            export_ngff(self.source, {"": self.folder}, self.dest, labels=["annotations"],
                        preserve_grid=False, expect_images=False)
        self.assertFalse(self.dest.exists())
        export_ngff(self.source, {"": self.folder}, self.dest, preserve_grid=False)
        self.assertEqual(read(self.dest / ".zattrs"), read(self.out / ".zattrs"))
        np.testing.assert_array_equal(zarr.open_group(str(self.dest), mode="r")["0"][:], crop)

    def test_missing_label_payload_fails_without_partial_output(self):
        image(self.source, self.data)
        (self.folder / "detections-label-index.csv").write_text("label,object_id,classification\n1,123,DAPI\n")
        with self.assertRaisesRegex(ValueError, "Missing exported label"):
            export_ngff(self.source, {"": self.folder}, self.dest, labels=["detections"], expect_images=False)
        self.assertFalse(self.dest.exists())

    def test_source_and_destination_are_protected(self):
        image(self.source, self.data)
        self.dest.mkdir()
        with self.assertRaises(FileExistsError):
            export_ngff(self.source, {"": self.folder}, self.dest)
        with self.assertRaises(ValueError):
            export_ngff(self.source, {"": self.folder}, self.source / "result")
        group(self.out, plate=dict(version="0.4"))
        with self.assertRaises(ValueError):
            export_ngff(self.out, {"../escape": self.folder}, self.root / "result")
        self.assertFalse((self.root / "escape").exists())

    def test_time_and_channel_chunk_limits(self):
        for shape in [(40, 4, 3, 512, 512), (2, 41, 12, 1500, 1900), (1, 3, 2, 8000, 6000)]:
            chunks = _chunks("tczyx", shape, np.dtype("float32"))
            self.assertEqual(chunks[0], 1)
            self.assertLessEqual(np.prod(chunks) * 4, MAX_BYTES)


if __name__ == "__main__":
    unittest.main()
