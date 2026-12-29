# Deploy the same image to Slurm

This integration uses the Bilayers config reader and file-attachment transfer in BIOMERO 2.9.0. It has been exercised on a local NL-BIOMERO 1.8.1 installation with the analysis integration enabled. Check for the attachment browser and `file-attachment` support before configuring another installation.

## Provision a worker

1. Build and verify the image using the [local instructions](../README.md#2--run-locally). This release is built from source. The Docker repository in config.yaml identifies the image for BIOMERO naming. Provision the SIF manually before enabling the workflow. No registry pull is required.
2. On a suitable Linux build host, create the SIF and install it in the workflow image directory. Replace the three paths with your site paths. The selected filename is significant for BIOMERO version discovery.

```sh
docker save local/bilayers_qupath_ci_workflow:v0.1.0 -o /tmp/qupath-ci.tar
apptainer build bilayers_qupath_ci_workflow_v0.1.0.sif docker-archive:///tmp/qupath-ci.tar
mkdir -p "$SLURM_IMAGES_PATH/qupathci" "$SLURM_SCRIPT_PATH/jobs"
install -m 755 bilayers_qupath_ci_workflow_v0.1.0.sif "$SLURM_IMAGES_PATH/qupathci/"
install -m 755 slurm/qupathci.sh "$SLURM_SCRIPT_PATH/jobs/"
```

3. Place local model directories under `$SLURM_IMAGES_PATH/qupathci/models`. The [job script](../slurm/qupathci.sh) mounts that directory read-only. It uses the same parameters as the BIOMERO job generator and explicitly binds only the selected input and output directories, temporary scratch and the optional model and approval paths. Apptainer must provide the singularity command and allow user binds. Provide a writable executable temporary filesystem with room for the working project. Scale RAM, disk, CPUs and time for your graph.
4. Merge [workflow.ini](../slurm/workflow.ini) into the shared web and worker configuration. Append the name to the indicated UI lists. Keep the Zarr v3 list unchanged. Select a CPU partition available at your site. The initial setting is four CPUs and 8 GiB. Keep server-side original-pixel comparison enabled. Reload the workflow list and confirm the attachment selector and replay checkbox. Reinstall the job file if your site regenerates scripts at initialization. Reprovision the local SIF if your site replaces local images during synchronization.
5. Start with one small image and the image round-trip example. Check the returned pixels before enabling expensive inference. Repeat with a small plate and nested labels. Validate registration or download under a separate test destination. Never overwrite the source store.

## Trust and data policy

Workflows can run arbitrary scripts and load external models. Limit execution to authorized users and isolated workers. A checksum detects file changes but cannot identify the author. Never enable broad execution for untrusted packages. Review code and data access, use nonprivileged workers and apply the site's network, storage and resource restrictions.

* Local operators can add `--trust-workflow` after reviewing the exact ZIP.
* On Slurm, place one approved ZIP digest per line in the administrator-owned, read-only `/etc/qupath-ci/approved.sha256` on each worker. Use `sha256sum reviewed.ciworkflow.zip` or `Get-FileHash reviewed.ciworkflow.zip -Algorithm SHA256`. Any change to that ZIP requires a new review. This policy is outside the BIOMERO form. No blanket trust parameter is supplied.
* The worker rejects damaged entries, traversal paths, duplicate names, unexpected members and archives exceeding 16 GiB unpacked or 20,000 members. Embedding model weights may exceed a site's attachment limit. Prefer reviewed worker models.
* Results and replay files may contain original pixels, identifying titles, measurements or script summaries. Apply the same sharing policy as for the source images. Abrupt node termination such as a power loss can leave scratch behind. Use job-scoped storage with scheduler cleanup.

## Mapping

The descriptor's image input supplies `--infolder`. The required file input accepts a ZIP FileAnnotation. BIOMERO transfers the attachment to the job input and passes its server-generated path in `WORKFLOW_BUNDLE`. The optional boolean maps to `ANIMATION`. The output directory flag occurs once, even though several artifact types are described. A single plate is processed as one job, preserving well assignments. Use separate jobs for different plates.

A job is complete only after the wrapper succeeds and the output folder contains deliverables. The runner does not write to the OMERO database. BIOMERO controls the import destination and whether to download, retain or register the results.
