# Returning images, labels and HCS plates

Use **Export** to choose intensity images, annotation masks, detection masks and measurement tables. The launcher writes one new `.ome.zarr` directory per source and Export branch when you request any of the first three. A plate stays a plate. Tables and label indexes are separate CSV files. If you request only plots and tables, the workflow does not return a Zarr store.

| Export selection | Returned data |
| --- | --- |
| Images | Final pixels from the connected branch, including the exported data type |
| Images and labels | Final pixels with `labels/annotations` and/or `labels/detections` under each image node |
| Labels only | Input intensity pixels as the parent of the exported masks, on an unchanged, aligned grid |
| Measurements only | CSV files for the populated tables |

A labels-only job still needs an image parent for [OME-NGFF 0.4 labels](https://ngff.openmicroscopy.org/0.4/). Include **Images** when exporting from a crop, projection, drift correction or other change of grid. Only export the intensities that belong with those objects. The workflow never copies pre-existing input masks as new segmentation results.

## Interpreting a result

For a single image, start at the root. For a plate, follow `plate.wells[].path` and then the well's `well.images[].path`. For example, a field might be `B/2/0`. The original row and column coordinates, field paths and acquisition identifiers stay attached to the selected fields. A subset contains only the wells and fields returned by QuPath.

1. Read the full-resolution intensity array named by `multiscales[0].datasets[0].path`.
2. Open the corresponding full-resolution array inside the required label group. Zero is background. Every nonzero value is an instance ID within that field and layer.
3. Match IDs to the `label` column of the corresponding `*-label-index.csv` for QuPath object IDs and classifications. Use the full-resolution array to measure objects. Small objects may disappear from reduced-resolution overviews.

QuPath omits label data for fields without objects. A requested empty layer gets a zero mask so field browsing stays consistent. The launcher checks the export summary and rejects missing layers with nonzero object counts.

**OMERO and BIOMERO.** These are NGFF label arrays. Visibility in a viewer depends on its label support. The exporter does not create native OMERO ROI records. Leave BIOMERO's `originalPixelsNotRequired` disabled for general workflows. Let the server decide if it can reference an existing image. A subset of a plate, a changed grid, new intensities or a missing canonical input can require a full copy.

## What is preserved

- Use an unpacked OME-NGFF 0.4 / Zarr v2 image or HCS plate. Image axes follow `tczyx` order with optional T, C and Z. The writer restores singleton axes omitted by QuPath on a matching grid. It preserves source coordinates and restores the original channel display settings for unchanged images.
- A full-resolution match requires equal data types and equal pixel values across all blocks. Only then can existing source overviews be reused. Changed images get fresh 2× XY means with edge padding. Overview label pixels are sampled from individual instance IDs. Image and label layers share the same overview geometry.
- A small field normally fits into one flat, Zstandard-compressed Blosc chunk per frame per resolution. For larger inputs the writer uses bounded tiles, splitting Z and C as needed, with a 64 MiB uncompressed output chunk limit. Reading and resampling use temporary memory in addition to that limit.
- For a 2008 × 2008 field without overviews the writer generates 1004, 502 and 251 px levels. A small standalone image up to 2048 px without overviews stays single-level. A larger slide gets progressively smaller levels. This layout supplies useful previews without an unnecessarily deep pyramid. Individual servers can apply their own pyramid policies.
- Image metadata and time-point sidecars accompany the matching image. The original plate-wide OME-XML is copied only for a complete, unchanged plate. This avoids references to missing images or outdated pixel types. Source transfer declarations and old consolidated indexes are excluded.

The writer uses Zarr-Python 3's array API with on-disk format 2 to control chunk boundaries and memory independently of plate size. Run `python -m unittest discover -s tests -p test_ngff.py` with NumPy, Zarr 3 and numcodecs installed.

## Try a synthetic plate

[plate-labels.json](../examples/plate-labels.json) runs Watershed Cell Detection on the **DAPI** channel with threshold 600. It exports intensity images, annotations, detections and cell measurements. The threshold is specific to this synthetic example. Inspect and tune it for real data.

Run this Python script in an empty working directory to make two wells with two fields each. It uses NumPy and Zarr 3.

```python
import numpy as np
import zarr

plate = zarr.open_group("plate.ome.zarr", mode="w-", zarr_format=2)
wells = [dict(path="A/1", rowIndex=0, columnIndex=0),
         dict(path="B/2", rowIndex=1, columnIndex=1)]
plate.attrs["plate"] = dict(version="0.4", name="CI Demo", wells=wells, field_count=2,
                            rows=[dict(name="A"), dict(name="B")],
                            columns=[dict(name="1"), dict(name="2")])
axes = [dict(name="t", type="time", unit="second"), dict(name="c", type="channel")]
axes += [dict(name=k, type="space", unit="micrometer") for k in "zyx"]
channels = [dict(label=name, color=color, active=True,
                 window=dict(min=0, max=65535, start=0, end=18000))
            for name, color in [("DAPI", "003CFF"), ("FITC", "00FF55")]]
y, x = np.ogrid[:384, :400]
for i, well in enumerate(wells):
    w = plate.create_group(well["path"])
    w.attrs["well"] = dict(version="0.4", images=[dict(path="0"), dict(path="1")])
    for field in range(2):
        image = w.create_group(str(field))
        rng = np.random.default_rng(5 + 2*i + field)
        values = np.zeros((1, 2, 1, 384, 400), dtype="uint16")
        for _ in range(24):
            cy, cx = rng.integers(10, 367, size=2)
            radius2 = (y-cy)**2 + (x-cx)**2
            for c, width in enumerate([40, 130]):
                signal = np.exp(-radius2 / width) * rng.integers(4000, 16000)
                values[0, c, 0] += signal.astype("uint16")
        levels = []
        for number, step in enumerate([1, 2]):
            data = np.ascontiguousarray(values[..., ::step, ::step])
            path = f"s{number}"
            image.create_array(path, data=data, chunks=data.shape)
            transform = dict(type="scale", scale=[1, 1, 1, 0.5*step, 0.5*step])
            levels.append(dict(path=path, coordinateTransformations=[transform]))
        image.attrs["multiscales"] = [dict(version="0.4", axes=axes, datasets=levels)]
        image.attrs["omero"] = dict(version="0.4", channels=channels)
```

Package the example with the WorkflowBundle CLI using `--all-wells` or export the configured workflow from CI Workflow. Supply `plate.ome.zarr` as the input and an empty output directory. In the reference run the detection label indexes contained 24, 24, 23 and 23 IDs in field order. The test checks each mask against its index, since a count alone cannot identify a swapped field.
