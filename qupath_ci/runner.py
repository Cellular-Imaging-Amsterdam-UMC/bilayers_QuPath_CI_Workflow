"""Run one isolated QuPath project per invocation, with transactional output."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile

from .bundle import approved, member_path, unpack
from .results import collect


def discover(root):
    # BIOMERO can place the workflow attachment next to the Zarr stores.
    def walk(folder):
        if folder.name.lower().endswith(".zarr"):
            if not (folder / ".zgroup").is_file() or not (folder / ".zattrs").is_file():
                raise ValueError(f"{folder.name}: expected an unpacked OME-Zarr 0.4 store")
            yield folder
            return
        for child in sorted(folder.iterdir()):
            if child.is_dir() and not child.is_symlink() and not child.name.startswith("."):
                yield from walk(child)
    stores = list(walk(root))
    if not stores:
        raise ValueError("No OME-Zarr stores found. Select NGFF 0.4 / Zarr v2 input in BIOMERO.")
    if len(set(f.name.lower() for f in stores)) != len(stores):
        raise ValueError("Use distinct store names within one submission")
    return stores


def bind(graph, mode, stores):
    if mode == "plate" and len(stores) != 1:
        raise ValueError("Submit one plate per job to retain its well map and analysis scope")
    for store in stores:
        attrs = json.loads((store / ".zattrs").read_bytes())
        if ("plate" in attrs) != (mode == "plate"):
            raise ValueError(f"Workflow source expects {mode}, incompatible with {store.name}")
        if mode == "images" and not attrs.get("multiscales"):
            raise ValueError(f"{store.name} is not a multiscale OME-Zarr image")
    if mode == "images":
        return stores
    settings = next(s["settings"] for s in graph["steps"] if s["kind"] == "HCS_PLATE")
    settings["platePath"] = str(stores[0])
    plate = attrs["plate"]
    acquired = {}
    for entry in plate["wells"]:
        member_path(entry["path"])
        row = plate["rows"][entry["rowIndex"]]["name"]
        col = str(plate["columns"][entry["columnIndex"]]["name"])
        key = row + (col.zfill(2) if col.isdigit() else col)
        acquired[key] = {"selected": True, "content": "E"}
    if not acquired:
        raise ValueError("Plate has no wells")
    if not settings.get("wells"):
        settings["wells"] = acquired
    return []


def engine(work):
    if os.name == "nt":
        base = Path(os.environ["QUPATH_BASE"])
        app, = base.glob("QuPath-v*-Windows/app")
        cp = os.pathsep.join([str(app / "*"), str(base / "QuPathExtensions/extensions/*")])
        java = Path(os.environ.get("JAVA_HOME", "")) / "bin/java.exe"
        return [str(java) if java.is_file() else "java", "-Djava.awt.headless=true",
                "--enable-native-access=ALL-UNNAMED", f"-Duser.home={work}", f"-Djava.io.tmpdir={work}",
                f"-Djava.util.prefs.userRoot={work}", "-cp", cp, "qupath.ext.ciworkflow.HeadlessWorkflow"]
    return [os.environ.get("QUPATH_CI_BIN", "/opt/qupath-ci/bin/qupath-ci")]


def _invoke(command, env, work, status):
    print("Starting headless QuPath", flush=True)
    with subprocess.Popen(command, env=env, cwd=work) as process:
        def cancel(sig, _):
            process.terminate()
            raise InterruptedError(f"Cancelled by signal {sig}")
        previous = signal.signal(signal.SIGTERM, cancel)
        try:
            code = process.wait()
        except BaseException:
            process.terminate()
            raise
        finally:
            signal.signal(signal.SIGTERM, previous)
    if not status.is_file():
        raise RuntimeError(f"No status returned by QuPath (exit {code}). Check runtime and memory limits.")
    state = json.loads(status.read_bytes())
    if code or state.get("state") != "Finished":
        raise RuntimeError(state.get("message") or f"QuPath failed with exit status {code}")
    return state


def run(infolder, outfolder, workflow_bundle, animation=False, trust_workflow=False):
    inputs = Path(infolder).resolve(strict=True)
    output = Path(outfolder).resolve()
    package = Path(workflow_bundle).resolve(strict=True)
    if inputs.is_relative_to(output) or output.is_relative_to(inputs) or package.is_relative_to(output):
        raise ValueError("Choose disjoint input and output directories")
    stores = discover(inputs)
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise FileExistsError("Choose an empty output directory for each job")
    with tempfile.TemporaryDirectory(prefix="ci-workflow-") as tmp:
        work = Path(tmp).resolve()
        recipe = work / "package"
        graph, mode, scripts = unpack(package, recipe, trust_workflow or approved(package))
        args = bind(graph, mode, stores)
        definition = recipe / "workflow.json"
        definition.write_text(json.dumps(graph, allow_nan=False), encoding="utf-8")
        status = work / "status.json"
        project = work / "project"
        env = os.environ.copy()
        env.update(QUPATH_CI_BILAYERS="1", QUPATH_CI_STATUS=str(status),
                   QUPATH_CI_ALLOW_SCRIPTS="1" if scripts else "0",
                   QUPATH_CI_ANIMATION=str(work / "workflow.html") if animation else "",
                   TMPDIR=tmp, TEMP=tmp, TMP=tmp, PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
        state = _invoke([*engine(work), definition, project, *args], env, work, status)
        folder = Path(state["output"]).resolve(strict=True)
        if not folder.is_relative_to(project.resolve()):
            raise ValueError("Results must belong to this temporary project")
        # Only final deliverables enter the output filesystem, where a rename requires no second copy.
        with tempfile.TemporaryDirectory(prefix=".staging-", dir=output) as stage:
            final = Path(stage)
            collect(graph, state, stores, mode == "plate", folder, final)
            if animation:
                shutil.copyfile(work / "workflow.html", final / "workflow.html")
            if not any(final.iterdir()):
                raise ValueError("No deliverables. Add Export or save plots or tables using Save Results.")
            moved = []
            try:
                for file in sorted(final.iterdir()):
                    dest = output / file.name
                    if dest.exists():
                        raise FileExistsError(dest)
                    moved.append(file.rename(dest))
            except BaseException:
                for file in moved:
                    file.rename(final / file.name)
                raise
            print(f"Finished: {len(moved)} deliverable(s)", flush=True)
