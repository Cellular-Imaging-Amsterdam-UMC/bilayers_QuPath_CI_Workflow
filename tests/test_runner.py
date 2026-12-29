from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from qupath_ci.bundle import unpack
from qupath_ci.runner import run


class RunnerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.package = self.root / "example.ciworkflow.zip"
        self.output = self.root / "out"
        self.input = self.root / "data/a.ome.zarr"
        self.input.mkdir(parents=True)
        (self.input / ".zgroup").write_text('{"zarr_format":2}')
        (self.input / ".zattrs").write_text('{"multiscales":[{}]}')
        self.graph = {"version": 1, "steps": [
            {"id": "source", "kind": "INPUT", "settings": {"projectImages": ["private.tif"]}},
            {"id": "clean", "kind": "DENOISE", "settings": {"keepOutputInProject": True, "python": "local"}},
            {"id": "plot", "kind": "INTERACTIVE_ANALYSIS", "settings": {}},
        ], "links": [{"source": "source", "target": "clean", "port": "IMAGES"},
                     {"source": "clean", "target": "plot", "port": "IMAGES"}]}

    def pack(self, mode="images", damage=False):
        graph = json.dumps(self.graph).encode()
        info = {"format": "qupath-ci-workflow", "version": 1, "workflow": "workflow.json", "input": mode,
                "assets": [{"path": "workflow.json", "size": len(graph), "sha256": sha256(graph).hexdigest()}]}
        with zipfile.ZipFile(self.package, "w") as archive:
            archive.writestr("manifest.json", json.dumps(info))
            archive.writestr("workflow.json", graph.replace(b"private", b"changed") if damage else graph)

    def test_graph_policy(self):
        self.pack()
        graph, mode, scripts = unpack(self.package, self.root / "work")
        self.assertEqual((mode, scripts), ("images", False))
        self.assertNotIn("projectImages", graph["steps"][0]["settings"])
        self.assertEqual(graph["steps"][1]["settings"], {"python": "", "keepOutputInProject": False})

    def test_modified_workflow(self):
        self.pack(damage=True)
        with self.assertRaisesRegex(ValueError, "Checksum"):
            unpack(self.package, self.root / "work")

    def test_zip_traversal(self):
        self.pack()
        with zipfile.ZipFile(self.package, "a") as archive:
            archive.writestr("../escaped", "no")
        with self.assertRaises(ValueError):
            unpack(self.package, self.root / "work", True)
        self.assertFalse((self.root / "escaped").exists())

    def test_reject_undeclared_code(self):
        self.graph["steps"][-1]["kind"] = "ANALYSIS"
        self.pack()
        with self.assertRaisesRegex(ValueError, "approval"):
            unpack(self.package, self.root / "work")
        self.assertTrue(unpack(self.package, self.root / "trusted", True)[2])

    def test_does_not_replace_outputs(self):
        self.pack()
        self.output.mkdir()
        (self.output / "precious").write_text("keep")
        with self.assertRaises(FileExistsError):
            run(self.input, self.output, self.package)
        self.assertEqual((self.output / "precious").read_text(), "keep")

    def test_reject_mixed_inputs(self):
        self.pack()
        (self.input / ".zattrs").write_text('{"plate":{}}')
        with self.assertRaisesRegex(ValueError, "incompatible"):
            run(self.input, self.output, self.package)

    def test_only_declared_results_and_replay(self):
        self.pack()
        def execute(command, env, work, status):
            self.work = work
            self.assertEqual(command[-1], self.input)
            folder = work / "project/run"
            (folder / "plot").mkdir(parents=True)
            (folder / "intermediate").write_text("private")
            (work / "workflow.html").write_text("animation")
            with zipfile.ZipFile(folder / "plot/analysis.zip", "w") as bundle:
                bundle.writestr("run.json", json.dumps({"artifacts": [{"title": "Signal", "path": "results/1/x.csv"}]}))
                bundle.writestr("results/1/x.csv", b"Time,Signal\n1,42\n")
                bundle.writestr("results/not-declared.png", b"no")
                bundle.writestr("input/table.csv", b"no")
            return {"output": str(folder)}
        with patch("qupath_ci.runner._invoke", execute), patch("qupath_ci.runner.engine", return_value=["java"]):
            run(self.input, self.output, self.package, True)
        self.assertFalse(self.work.exists())
        self.assertEqual(sorted(p.name for p in self.output.iterdir()), ["plot-001-Signal.csv", "workflow.html"])

    def test_failed_job_cleans_scratch(self):
        self.pack()
        def fail(command, env, work, status):
            self.work = work
            (work / "segment.ome.zarr").mkdir()
            raise RuntimeError("interrupted")
        with patch("qupath_ci.runner._invoke", fail), patch("qupath_ci.runner.engine", return_value=["java"]):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                run(self.input, self.output, self.package)
        self.assertFalse(self.work.exists())
        self.assertFalse(list(self.output.iterdir()))
