# QuPath CI Workflow for Bilayers

Run a workflow designed in QuPath on a set of OMERO images or on **one HCS plate per submission**. The same Linux container works on a workstation with Docker and on Slurm through Apptainer. This repository contains the [Bilayers descriptor](config.yaml), local launcher, job adapter and NGFF output writer.

## 1 · Package a workflow

Use [CI Workflow 0.1.52](https://github.com/Cellular-Imaging-Amsterdam-UMC/qupath-ci-workflow/releases/tag/v0.1.52) with the CI extensions used by your graph. The tested host is QuPath 0.7.1.

1. Choose one **Project images** or **HCS Plate** source. Add the processing steps. Replace any **Send to OMERO** card with **Save Results** or **Export**. BIOMERO handles result transfer.
2. Connect **Save Results** for plots and tables. Use an **Export** card for each image branch you want to return. You can connect both image and object or measurement ports.
3. Choose **Bilayers…** beside **Save As…**. Keep the saved well selection and template for plates of the same layout, or select **Use every acquired well on the new plate**. Choose **Use models installed on the worker** if matching weights are already installed.
4. Save the new `.ciworkflow.zip` file. Review its scripts and assets before attaching it to OMERO. The desktop selection, local model paths and image pixels stay on the workstation. The original workflow is unchanged.

The package contains a versioned manifest, workflow.json, referenced local assets and SHA-256 digests. One attachment keeps settings, classifiers and weights together and avoids links to mutable external files. When using a model preset, install the same model version on each worker. For a CLI export, see the [WorkflowBundle command](https://github.com/Cellular-Imaging-Amsterdam-UMC/qupath-ci-workflow#export-for-bilayers--biomero).

## 2 · Run locally

Use Python 3.10+ for the launcher, Docker with Linux amd64 containers, and [QuPath7-StandAlone-Full](https://github.com/Cellular-Imaging-Amsterdam-UMC/QuPath7-StandAlone-Full/tree/d075c5a3a42d108bc03e4449756eeb6a66aef2a5/docker). From the folder containing both repositories, build the shared CPU runtime and the small adapter.

```sh
cd QuPath7-StandAlone-Full
python docker/stage.py ../qupath-job --fetch
docker compose -f ../qupath-job/compose.yaml build qupath
docker compose -f ../qupath-job/compose.yaml run --rm qupath --smoke
cd ../bilayers_QuPath_CI_Workflow
docker build -t local/bilayers_qupath_ci_workflow:v0.1.0 .
python launcher.py --infolder samples --outfolder out --workflow-bundle demo.ciworkflow.zip --animation
```

On Windows, double-click **launch.cmd** for the file picker or pass the same command-line arguments. Without Docker use `launch.cmd --engine windows --infolder samples --outfolder out --workflow-bundle demo.ciworkflow.zip`. Native execution needs a configured Windows Standalone Full installation with CI Workflow 0.1.52, its Python environment and Java 25. The launcher checks QUPATH_JAVA_HOME, JAVA_HOME, PATH and common Windows JDK directories. It leaves the global Java version unchanged. Set `--standalone` if Standalone is outside the adjacent QuPath7-StandAlone-Full folder. The optional file picker uses Tk.

The launcher mounts input and models read-only. Point `--models` to an alternate model root, e.g. one containing cellpose3/cyto3. Docker jobs run offline. Use `--scratch` with a large local temporary disk for long plates. Choose a new or empty destination outside the input folder.

## 3 · Submit through BIOMERO

Follow the [operator guide](docs/biomero.md) once per installation.

* In OMERO, attach the exported ZIP as a file, choose the source images **together** or one plate, then select **QuPath CI Workflow** (shown as **Qupathci** on BIOMERO 2.9). Use **OME-Zarr 0.4** for data transfer.
* Select the attachment for **CI Workflow package**. BIOMERO transfers it and supplies its path on Slurm. A path on your desktop is not accessible to the compute node.
* Enable **Include HTML replay** for a standalone presentation. This changes presentation only. The analysis still uses the entire selection. Large replays can exhaust the CI Workflow media budget.
* Collect the results through BIOMERO. Download the result archive to obtain the standalone HTML and files that your OMERO importer does not display directly.

## Output contract

| Workflow choice | Files returned |
| --- | --- |
| Save Results | Declared PNG plots and images, CSV or TSV tables |
| Terminal analysis without Save Results | Supported PNG and tabular artifacts from its results manifest |
| Export | Selected image or HCS OME-Zarr, optional annotation and detection masks, label indices and selected measurement CSVs |
| Include HTML replay | One offline workflow.html with previews and final results |

**No intermediate project is returned.** Keep images and Keep fields are forced off on the worker. A private temporary project holds working images during execution and is removed when the job finishes or fails normally. Job and scheduler logs stay with the operator. A workflow with no supported results fails clearly unless a replay alone was requested. PDF, text, movies, SVG and internal analysis archives are outside the returned file set.

Use one output per source field per Export step. A selection of multiple crops from a single field needs separate, unambiguous outputs. Request **Images** as well as labels after any change of grid. Labels-only exports use the original intensity image as the NGFF parent. The [storage and labels guide](docs/ngff.md) covers chunk sizes, overview levels, field mapping, BIOMERO Shallower and a reproducible synthetic plate.

## Examples and checks

* [Single image or set](examples/images.json) and [whole plate](examples/plate.json) check the pixel round trip.
* [Plate with labels](examples/plate-labels.json) applies QuPath watershed to DAPI. [Make the test data](docs/ngff.md#try-a-synthetic-plate).
* [Time course](examples/frame-signal.json) measures a channel named Signal in three frames and returns its mean as a plot and table.

Download the [ready-to-run example ZIPs](https://github.com/Cellular-Imaging-Amsterdam-UMC/bilayers_QuPath_CI_Workflow/releases/tag/v0.1.0) or start with these editable QuPath graph files. Export an edited graph as a package before running the adapter. Run `python -m unittest discover -s tests` with NumPy 2, Zarr 3.1 and numcodecs, or use the container environment. The tests cover manifest integrity, rejection of unapproved code, cleanup, export filtering, HCS subsets and mask integrity.

The CPU runtime includes supported Python model backends. Supply approved model weights separately. CUDA-only models, R scripts, GUI-dependent steps and interactive prompts are outside this Linux build. The wrapper is MIT licensed. QuPath, the CI extensions, model files and their dependencies retain their respective licenses.
