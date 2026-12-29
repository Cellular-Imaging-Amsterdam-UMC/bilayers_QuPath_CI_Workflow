#!/bin/bash
#SBATCH --job-name=omero-job-qupathci
#SBATCH --cpus-per-task=4
#SBATCH --mem=8G
#SBATCH --time=24:00:00
#SBATCH --output=omero-%j.log
#SBATCH --open-mode=append
set -euo pipefail

# The BIOMERO 2.9 template can submit the variables either as an env file or directly.
if [[ -n "${1:-}" && -f "$1" ]]; then
    . "$1"
fi
: "${IMAGE_PATH:?}" "${SINGULARITY_IMAGE:?}" "${DATA_PATH:?}" "${WORKFLOW_BUNDLE:?}"
module load singularity >/dev/null 2>&1 || true
input="$DATA_PATH/data/in"
output="$DATA_PATH/data/out"
mkdir -p "$output"
scratch=$(mktemp -d "${SLURM_TMPDIR:-/tmp}/qupathci-XXXXXXXX")
trap 'rmdir "$scratch" 2>/dev/null || true' EXIT
export APPTAINER_BINDPATH="$input:$input:ro,$output:$output:rw,$scratch:/tmp:rw"
if [[ -d "$IMAGE_PATH/models" ]]; then
    APPTAINER_BINDPATH+=",$IMAGE_PATH/models:/opt/qupath-ci/models:ro"
fi
if [[ -f /etc/qupath-ci/approved.sha256 ]]; then
    APPTAINER_BINDPATH+=",/etc/qupath-ci/approved.sha256:/etc/qupath-ci/approved.sha256:ro"
fi
echo "Running QuPath CI Workflow on $(hostname)"
singularity run --cleanenv --no-home --no-mount cwd \
    --env "SLURM_CPUS_PER_TASK=${SLURM_CPUS_PER_TASK:-4}" \
    "$IMAGE_PATH/$SINGULARITY_IMAGE" \
    --infolder="$input" --outfolder="$output" \
    --workflow-bundle="$WORKFLOW_BUNDLE" --animation="${ANIMATION:-false}"
test -n "$(find "$output" -mindepth 1 -maxdepth 1 -print -quit)"
echo "Job completed successfully."
