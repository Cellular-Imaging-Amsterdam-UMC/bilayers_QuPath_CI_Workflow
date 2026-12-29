"""Bilayers entry point for Docker, Apptainer and local command-line jobs."""
import argparse
import sys

from qupath_ci.runner import run


def boolean(value):
    flag = value.lower().strip()
    if flag in ("yes", "true", "1", "on"):
        return True
    if flag in ("no", "false", "0", "off", "", "none"):
        return False
    raise argparse.ArgumentTypeError("Use true or false")


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--infolder", required=True, help="OME-Zarr directory or folder of stores")
    cli.add_argument("--outfolder", required=True, help="Empty destination directory")
    cli.add_argument("--workflow-bundle", required=True, help="Exported .ciworkflow.zip")
    cli.add_argument("--animation", nargs="?", const=True, default=False, type=boolean,
                     help="Include a standalone workflow.html")
    cli.add_argument("--trust-workflow", action="store_true",
                     help="Permit this reviewed package to run scripts or load model files locally")
    cli.add_argument("--local", action="store_true", help=argparse.SUPPRESS)
    return cli


if __name__ == "__main__":
    args = vars(parser().parse_args())
    args.pop("local")
    try:
        run(**args)
    except Exception as error:
        print(f"CI Workflow failed: {error}", file=sys.stderr)
        sys.exit(1)
