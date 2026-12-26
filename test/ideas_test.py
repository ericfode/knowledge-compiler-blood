import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


TOOL = Path(__file__).resolve().parents[1]


class IdeaTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.out = self.work / "private output"
        self.repo = self.work / "source"
        self.repo.mkdir()
        self.runner = self.work / "assistant"
        self.runner.write_text("""#!/usr/bin/env python3
import sys, json
from pathlib import Path
p = Path(__file__).parent
(p / "input").write_text(sys.stdin.read())
Path(sys.argv[sys.argv.index("--output-last-message")+1]).write_bytes((p / "answer").read_bytes())
""")
        self.runner.chmod(0o700)
        self.env = dict(os.environ, KC_REPO=str(self.repo), KC_OUT=str(self.out), KC_WEB="",
                        KC_GUIDES="", KC_CODEX=str(self.runner), KC_PRUNE="0")
        self.current = self.out / "current"
        self.git("init", "-q", "-b", "main")
        self.file = self.repo / "warehouse.ts"
        self.commit("export function canShip(stock: number) {\n  return stock > 0\n}\n")
        self.library("update")
        self.page = "wiki/sources/root--1.md"
        self.card = dict(id="available", covers=[self.page, "index.md"], kind="branch", topic="Shipping",
                         title="Is there enough stock?", summary="One item is enough to start.",
                         steps=[[title, title, "warehouse.ts", 1, 2, op] for title, op in
                                [("Read stock", "readState"), ("Any left?", "checkLimit"),
                                 ("Ship one", "transferCargo"), ("Wait", "wait")]])
        self.answer = self.work / "answer"
        self.answer.write_text(json.dumps(self.card))

    def git(self, *args):
        return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                                        "-c", "commit.gpgsign=false", *args], cwd=self.repo, text=True).strip()

    def commit(self, code):
        self.file.write_text(code)
        self.git("add", ".")
        self.git("commit", "-qm", "stock")

    def library(self, *args, success=True):
        command = [str(TOOL / "library"), "--local", *args]
        result = subprocess.run(command, env=self.env, capture_output=True, text=True, timeout=35)
        self.assertEqual(result.returncode == 0, success, result.stderr)

    def diagrams(self):
        return json.loads((self.current / "diagrams.json").read_bytes())

    def test_generate_from_committed_source_and_withhold_after_a_change(self):
        self.file.write_text("uncommitted")
        self.library("diagram", self.page, "What can ship?")
        prompt = (self.work / "input").read_text()
        self.assertIn("return stock > 0", prompt)
        self.assertNotIn("uncommitted", prompt)
        diagram = self.diagrams()[self.page]
        self.assertEqual(diagram["kind"], "branch")
        self.assertEqual(self.diagrams()[diagram["guide"]], diagram)
        self.assertIn(self.card["title"], (self.current / "graph.html").read_text())
        before = self.current.resolve()
        self.library("update")
        self.assertEqual(before, self.current.resolve())
        self.commit("export const enough = false\n")
        self.library("update")
        self.assertFalse(self.diagrams()[self.page]["kind"])
        self.assertNotIn(diagram["guide"], self.diagrams())
        self.assertEqual(json.loads((self.current / "report.json").read_bytes())["withheld"], 1)

    def test_invalid_answer_preserves_the_prior_explanation(self):
        self.library("diagram", "index.md")
        before = self.current.resolve()
        for text in ["bad json", "{}", self.answer.read_text().replace("readState", "inventedVerb"),
                     self.answer.read_text().replace("warehouse.ts", "private.ts"),
                     self.answer.read_text().replace("1, 2", "1, 99"), self.answer.read_text().replace("Any left?", "<script>")]:
            self.answer.write_text(text)
            self.library("diagram", "index.md", success=False)
            self.assertEqual(before, self.current.resolve())
        self.assertEqual(self.diagrams()["index.md"]["title"], self.card["title"])

    def test_unsafe_source_does_not_reach_the_model(self):
        self.commit('export const password = "only_a_test_credential"\n')
        self.library("diagram", self.page, success=False)
        self.assertFalse((self.work / "input").exists())

    def test_offline_batch_requires_revision_and_exclusive_coverage(self):
        path = self.work / "batch.json"
        before = self.current.resolve()
        for revision, ideas in [("0" * 40, [self.card]), (self.git("rev-parse", "HEAD"), [self.card, dict(self.card, id="other")])]:
            path.write_text(json.dumps(dict(revision=revision, ideas=ideas)))
            self.library("import-diagrams", str(path), success=False)
            self.assertEqual(before, self.current.resolve())
        path.write_text(json.dumps(dict(revision=self.git("rev-parse", "HEAD"), ideas=[self.card])))
        subprocess.run([str(TOOL / "library"), "--offline", "import-diagrams", str(path)], env=self.env, check=True)
        self.assertEqual(self.diagrams()["index.md"], self.diagrams()[self.page])
        self.assertFalse((self.work / "input").exists())


if __name__ == "__main__":
    unittest.main()
