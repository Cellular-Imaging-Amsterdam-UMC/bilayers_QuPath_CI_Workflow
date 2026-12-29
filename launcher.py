"""Local CI Workflow launcher. With no arguments, choose the bundle, input and output interactively."""
from contextlib import nullcontext
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from wrapper import parser

ROOT = Path(__file__).resolve().parent
DEFAULT_IMAGE = "local/bilayers_qupath_ci_workflow:v0.1.0"


def choose():
    from tkinter import Tk, filedialog, messagebox
    root = Tk()
    root.withdraw()
    try:
        bundle = filedialog.askopenfilename(title="CI Workflow package", filetypes=[("CI Workflow", "*.zip")])
        if not bundle:
            return []
        source = filedialog.askdirectory(title="OME-Zarr image, one plate or folder of images", mustexist=True)
        if not source:
            return []
        output = filedialog.askdirectory(title="Empty results folder")
        if not output:
            return []
        args = ["--workflow-bundle", bundle, "--infolder", source, "--outfolder", output]
        if messagebox.askyesno("CI Workflow", "Include an offline HTML replay in the results?"):
            args.append("--animation")
        engine = messagebox.askyesnocancel("CI Workflow", "Run in Docker?\nYes uses the Linux container."
                                          "\nNo uses a local Windows Standalone installation.")
        if engine is None:
            return []
        if not engine:
            args += ["--engine", "windows"]
        import json
        import zipfile
        with zipfile.ZipFile(bundle) as archive:
            if archive.getinfo("manifest.json").file_size > 8 * 1024**2:
                raise ValueError("Bundle manifest is too large")
            info = json.loads(archive.read("manifest.json"))
        if info.get("scripts") or len(info.get("assets", [])) > 1:
            if not messagebox.askyesno("Review package", "This package includes scripts or model files."
                                      "\nOnly continue if you reviewed it and trust its author. Run it?", default="no"):
                return []
            args.append("--trust-workflow")
        return args
    finally:
        root.destroy()


def windows_java(env):
    """Choose Java 25 for this process only, leaving the global JDK untouched."""
    candidates = []
    for key in ("QUPATH_JAVA_HOME", "JAVA_HOME"):
        if env.get(key):
            candidates.append(Path(env[key]) / "bin/java.exe")
    on_path = shutil.which("java")
    if on_path:
        candidates.append(Path(on_path))
    programs = Path(env.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "Programs"
    system = Path(env.get("ProgramFiles", "C:/Program Files"))
    for folder in (programs / "QuPathDevJdk", programs / "Eclipse Adoptium",
                   system / "Eclipse Adoptium", system / "Java", system / "Microsoft"):
        candidates.extend(sorted(folder.glob("jdk-25*/bin/java.exe"), reverse=True))
    for java in dict.fromkeys(candidates):
        if not java.is_file():
            continue
        try:
            result = subprocess.run([java, "-version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0 and re.search(rb'version "25[."]', result.stdout):
            return java.parent.parent
    raise ValueError("Install Java 25 or point QUPATH_JAVA_HOME to its installation directory")


def run(args):
    source = Path(args.infolder).resolve(strict=True)
    package = Path(args.workflow_bundle).resolve(strict=True)
    dest = Path(args.outfolder).resolve()
    if not package.is_file() or not source.is_dir():
        raise ValueError("Choose a workflow ZIP file and a directory of input data")
    if dest.is_relative_to(source) or source.is_relative_to(dest) or package.is_relative_to(dest):
        raise ValueError("Use a separate output directory outside the input")
    dest.mkdir(parents=True, exist_ok=True)
    if any(dest.iterdir()):
        raise FileExistsError("Use an empty output folder")
    base = Path(args.standalone).resolve()
    extra = ["--animation", str(args.animation)]
    if args.trust_workflow:
        extra.append("--trust-workflow")
    if args.engine == "windows":
        if os.name != "nt":
            raise ValueError("Use --engine docker on Linux or macOS")
        python = base / "PythonEnvs/qupathenv/python.exe"
        if not python.is_file():
            raise ValueError("Specify QuPath7-StandAlone-Full with --standalone")
        env = os.environ.copy()
        env.update(QUPATH_BASE=str(base), QUPATH_FULL_PYTHON=str(python),
                   QUPATH_FULL_RSCRIPT=str(base / "REnvs/qupath-r/bin/Rscript.exe"),
                   PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1",
                   HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
        env["PATH"] = os.pathsep.join([str(python.parent), str(python.parent / "Library/bin"),
                                       str(python.parent / "Scripts"), env["PATH"]])
        for key, subdir in {"CELLPOSE3_LEGACY_LOCAL_MODELS_PATH": "cellpose3",
                            "CELLPOSE_LOCAL_MODELS_PATH": "cellpose-sam", "CI_DL_STARDIST_MODELS": "stardist",
                            "CI_DL_INSTANSEG_MODELS": "instanseg", "CI_DL_MICROSAM_MODELS": "microsam",
                            "SPOTIFLOW_LOCAL_MODELS_PATH": "spotiflow", "SPOTIFLOW_CACHE_DIR": "spotiflow",
                            "CI_TRACKASTRA_MODELS": "trackastra"}.items():
            env[key] = str(base / "models" / subdir)
        env["STARDIST_LOCAL_MODELS_PATH"] = str(base / "stardist_models")
        env["JAVA_HOME"] = str(windows_java(env))
        env["PATH"] = str(Path(env["JAVA_HOME"]) / "bin") + os.pathsep + env["PATH"]
        command = [python, "-B", ROOT / "wrapper.py", "--infolder", source, "--outfolder", dest,
                   "--workflow-bundle", package, *extra]
        return subprocess.call(command, env=env)
    if args.build:
        subprocess.run(["docker", "build", "-t", args.image, str(ROOT)], check=True)
    command = ["docker", "run", "--rm", "--init", "--network", "none", "--cap-drop", "ALL",
               "--security-opt=no-new-privileges", "--pull=never"]
    if hasattr(os, "getuid"):
        command.extend(["--user", f"{os.getuid()}:{os.getgid()}"])
    def bind(path, target, writable=False):
        if "," in str(path):
            raise ValueError("Use Docker mount paths without commas")
        command.extend(["--mount", f"type=bind,src={path},dst={target}" + ("" if writable else ",readonly")])
    inside = "/data/in"
    if source.name.lower().endswith(".zarr"):
        inside += "/" + source.name
    bind(source, inside)
    bind(dest, "/data/out", True)
    bind(package, "/data/package.zip")
    models = Path(args.models).resolve(strict=True) if args.models else base / "models"
    if models.is_dir():
        if dest.is_relative_to(models) or models.is_relative_to(dest):
            raise ValueError("Keep the model and results folders separate")
        bind(models, "/opt/qupath-ci/models")
    with tempfile.TemporaryDirectory(dir=args.scratch) if args.scratch else nullcontext() as scratch:
        if scratch:
            bind(Path(scratch).resolve(), "/scratch", True)
            command.extend(["-e", "TMPDIR=/scratch"])
        command += [args.image, "--infolder", inside, "--outfolder", "/data/out",
                    "--workflow-bundle", "/data/package.zip", *extra]
        return subprocess.call(command)


def main():
    cli = parser()
    cli.description = __doc__
    cli.add_argument("--engine", choices=("docker", "windows"), default="docker")
    cli.add_argument("--image", default=DEFAULT_IMAGE, help="Local Docker tag")
    cli.add_argument("--build", action="store_true", help="Build the wrapper from the local Standalone image")
    cli.add_argument("--standalone", default=os.environ.get("QUPATH_BASE", ROOT.parent / "QuPath7-StandAlone-Full"))
    cli.add_argument("--models", help="Read-only Docker model directory, defaults to Standalone models")
    cli.add_argument("--scratch", help="Writable parent for temporary processing data in Docker")
    options = sys.argv[1:] or choose()
    if not options:
        return 0
    return run(cli.parse_args(options))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"CI Workflow: {error}")
