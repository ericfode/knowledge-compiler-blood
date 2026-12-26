import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from activity import catalog, describe, prompt
from history import compile_history, publish, reader_pages, root
from sessions import Record, Sources, action, antigravity_path, fields, pages


class HistoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.repo = self.home / "src/example"
        self.repo.mkdir(parents=True)
        self.sources = Sources(self.repo, [self.repo], "git@github.com:test/example.git", {}, self.home)

    def test_task_gaps_and_context(self):
        row = Record("codex", "c", 0, "b")
        parent = Record("codex", "b", 0, "a")
        for t, label in [(0, "edit"), (1, "edit"), (2, "test"), (3, "review"), (2_000_000, "edit")]:
            row.add(t, label)
        self.assertEqual(row.episodes, [["edit", "test", "review"], ["edit"]])
        self.assertEqual(row.example(["test", "review"]), dict(before="edit", after="", date="1970-01-01"))
        self.assertEqual(root(row, {parent.id: parent}), "codex:a")
        with self.assertRaises(ValueError):
            root(row, {parent.id: parent, "codex:a": row})
        with self.assertRaises(ValueError):
            Record("codex", "c", 0, "secret text")

    def test_git_only_diagram_ends_at_the_commit_in_the_prompt(self):
        row = Record("claude-web", "sample", 0, coverage="commit")
        row.links = [str(n) for n in range(10, 0, -1)]
        row.subjects = {sha: dict(date="2026-01-01", title=f"Change {sha}", path="") for sha in row.links}
        session = dict(id=row.id, actions={}, links=row.links)
        data = dict(project="Example", sessions=[session], workers=[], patterns=[])
        describe(data, {row.id: row}, {})
        self.assertEqual([s["title"] for s in session["flow"]], [f"Change {n}" for n in range(3, 11)])
        self.assertIn("Change 10. Only Git", session["description"])
        self.assertIn("Review commit 10", session["prompt"])

    def test_labels_and_workspace_boundaries(self):
        self.assertEqual(action("bash", {"command": "FOO=1 bun run test private"}, {}), "test")
        self.assertIsNone(action("bash", {"command": "bun test-data"}, {}))
        self.assertEqual(action("call_mcp_tool", {"ToolName": "demo", "Arguments": {"code": "return db.orders"}},
                                {"demo": {"db.orders": "order"}}), "order")
        self.assertTrue(self.sources.workspace(self.repo.as_uri()))
        self.assertFalse(self.sources.workspace(self.repo.as_uri() + "-other"))
        self.assertFalse(self.sources.workspace("file://elsewhere" + str(self.repo)))
        self.assertEqual(fields(b"\x08\x81\x01\x22\x03abc"), {1: 129, 4: b"abc"})
        with self.assertRaises(ValueError):
            fields(b"\x22\x04abc")

    def test_codex_checks_origin_and_excludes_guardians(self):
        folder = self.home / ".codex"
        folder.mkdir()
        with closing(sqlite3.connect(folder / "state_5.sqlite")) as db, db:
            db.execute("CREATE TABLE threads(id,cwd,git_origin_url,source,created_at)")
            db.executemany("INSERT INTO threads VALUES (?,?,?,?,0)", [
                ("keep", "/old", "https://github.com/test/example", "cli"),
                ("other", str(self.repo), "https://github.com/else/example", "cli"),
                ("guard", str(self.repo), None, '{"subagent":{"other":"guardian"}}'),
            ])
        with closing(sqlite3.connect(folder / "thread_history_1.sqlite")) as db, db:
            db.execute("CREATE TABLE thread_items(thread_id,item_type,created_at_ms,item_json,rollout_ordinal)")
            db.execute("""INSERT INTO thread_items VALUES ('keep','commandExecution',2,'{"command":"bun test"}',2),
                        ('keep','fileChange',1,'{"changes":[{"path":"/old/file.ts","diff":"private"}]}',1),
                        ('other','fileChange',1,'{}',1)""")
        self.sources.catalog = {"file.ts"}
        rows = list(self.sources.codex())
        self.assertEqual([(r.id, r.episodes) for r in rows], [("codex:keep", [["edit", "test"]])])
        self.assertEqual(rows[0].files, {("edit", "file.ts"): 1})
        self.assertEqual(self.sources.skipped, {"codexGuardian": 1})

    def test_file_targets_are_scoped_to_the_snapshot_and_counted_once_per_attempt(self):
        self.sources.catalog = {"lib/file.ts", "test case.ts"}
        r = Record("codex", "item", 0)
        def add(tool, **args):
            r.observe(0, tool, args, self.sources, self.repo)
        add("commandExecution", command="cat lib/file.ts", commandActions=[{"type": "read", "path": str(self.repo / "lib/file.ts")}])
        add("shell", command="bun test 'test case.ts'")
        add("shell", command="cat file.ts", workdir=str(self.repo / "lib"))
        add("patch", patchText="*** Begin Patch\n*** Update File: lib/file.ts\n+private\n*** End Patch")
        add("edit_file", Path=(self.repo / "lib/file.ts").as_uri())
        add("read_file", Path=str(self.repo) + "-other/lib/file.ts")
        add("read", path="/unknown/lib/file.ts")
        add("read", path="file://other" + str(self.repo / "test case.ts"))
        add("Read", file_path="../example/lib/file.ts")
        add("Read", file_path="private.json")
        add("shell", command="cat lib/file.ts", workdir="/unrelated")
        add("shell", command="rg 'lib/file.ts'")
        add("shell", command="echo lib/file.ts")
        self.assertEqual(r.files, {("read", "lib/file.ts"): 1, ("command", "test case.ts"): 1,
                                   ("command", "lib/file.ts"): 1, ("edit", "lib/file.ts"): 2})
        self.assertEqual(list(r.flow), ["read", "test", "edit"])
        self.assertEqual(r.flow["test"]["path"], "test case.ts")

    def test_prompt_does_not_pair_an_edit_with_an_unrelated_test_from_the_same_session(self):
        entries = [dict(kind="edit", path="src/orders.ts"), dict(kind="read", path="src/pilots.ts"),
                   dict(kind="command", path="test/other.test.ts")]
        session = dict(actions={"edit": 1, "test": 1}, files=entries)
        self.assertNotIn("other.test.ts", prompt(session, None, "Example", {}))
        entries[0]["path"] = "test/orders.test.ts"
        self.assertIn("Which behavior does test/orders.test.ts check?", prompt(session, None, "Example", {}))
        entries.pop(0)
        self.assertNotIn("proposed changes", prompt(session, None, "Example", {}))

    def test_guides_match_the_cited_file_even_when_a_catalog_groups_several_files(self):
        key = "wiki/concepts/example.md"
        pages = [dict(id="wiki/sources/src.md", body="## [a](repo:/blob/r/a.ts)\n## [b](repo:/blob/r/b.ts)"),
                 dict(id=key, title="How is B used?")]
        refs = {key: [dict(path="b.ts", first=2, last=4)]}
        (self.home / "pages.json").write_text(json.dumps(pages))
        (self.home / "sources.json").write_text(json.dumps(refs))
        files = catalog(self.home, dict(revision="r", web="repo:", entries=2))
        self.assertNotIn("guides", files["a.ts"])
        self.assertEqual(files["b.ts"]["guides"], [dict(page=key, title="How is B used?", first=2, last=4)])

    def test_antigravity_recovers_only_the_structured_local_target(self):
        def field(number, data):
            return bytes([8 * number + 2, len(data)]) + data
        for kind in (2, 4):
            body = field(2, field(3, field(9, field(kind, field(1, b"file:///tree/main.ts")))))
            self.assertEqual(antigravity_path(b"\xe2\x08" + bytes([len(body)]) + body), {"Path": "file:///tree/main.ts"})
        for bad in (b"", b"\x03", None, b"file:///tree/main.ts"):
            self.assertEqual(antigravity_path(bad), {})

    def test_opencode_pagination(self):
        with patch("sessions.request", side_effect=[
            {"data": [1], "cursor": {"next": "abc"}}, {"data": [2], "cursor": {}}
        ]) as fetch:
            self.assertEqual(list(pages("cli", "session.list", "project=demo")), [1, 2])
            args = fetch.call_args.args
            self.assertIn("project=demo", args)
            self.assertIn("cursor=abc", args)
            self.assertNotIn("order=asc", args)

    def test_active_opencode_records_can_reappear_when_the_list_moves(self):
        a, b = {"id": "a"}, {"id": "b"}
        for method in ["session.list", "session.message.list"]:
            with patch("sessions.request", side_effect=[
                {"data": [a], "cursor": {"next": "one"}},
                {"data": [a, b], "cursor": {"next": "two"}},
                {"data": [b], "cursor": {"next": "three"}},
            ]):
                self.assertEqual(list(pages("cli", method, "project=demo")), [a, b])

    def test_opencode_uses_the_session_workspace_and_keeps_failed_attempts_visible(self):
        self.sources.catalog = {"src/check.ts"}
        session = {"id": "s", "projectID": "p", "location": {"directory": "/other/tree"}, "time": {"created": 1}}
        message = {"time": {"created": 2}, "content": [
            {"type": "tool", "name": "read", "state": {"input": {"path": "/other/tree/src/check.ts"}}},
            {"type": "tool", "name": "patch", "state": {"input": "*** Update File: src/check.ts", "status": "error"}},
            {"type": "tool", "name": "shell", "state": {"input": {"command": "bun test src/check.ts"}, "status": "completed"}},
        ]}
        with patch("sessions.request", side_effect=[{"project": {"id": "p"}}, {"data": [session], "cursor": {}},
                                                    {"data": [message], "cursor": {}}]):
            row, = self.sources.opencode()
        self.assertEqual(row.episodes, [["read", "edit", "test"]])
        self.assertEqual({name for _, name in row.files}, {"src/check.ts"})
        self.assertEqual(row.results, {("edit", "failed"): 1, ("test", "completed"): 1})

    def test_antigravity_inherits_only_when_a_child_has_no_workspace(self):
        folder = self.home / ".gemini/antigravity"
        folder.mkdir(parents=True)
        with closing(sqlite3.connect(folder / "conversation_summaries.db")) as db, db:
            db.execute("CREATE TABLE conversation_summaries(conversation_id,workspace_uris,parent_conversation_id,last_modified_time)")
            db.executemany("INSERT INTO conversation_summaries VALUES (?,?,?,1000)", [
                ("parent", json.dumps([self.repo.as_uri()]), ""),
                ("child", "", "parent"),
                ("grandchild", "[]", "child"),
                ("different", json.dumps([self.repo.as_uri() + "-other"]), "parent"),
                ("unrelated", "", "different"),
            ])
        rows = {r.id: r for r in self.sources.antigravity()}
        self.assertEqual(len(rows), 3)
        self.assertEqual(root(rows["antigravity:grandchild"], rows), "antigravity:parent")

    def test_archived_amp_deduplicates_and_ignores_user_blocks(self):
        hit = {"id": "T-example", "updatedAt": 1000}
        thread = {"id": "T-example", "created": 10, "messages": [
            {"role": "user", "content": [{"type": "tool_use", "name": "write"}]},
            {"role": "assistant", "content": [{"type": "tool_use", "name": "read"}]},
        ]}
        with patch("sessions.request", side_effect=[[hit], [hit], thread]):
            rows = list(self.sources.amp())
            self.assertEqual([r.episodes for r in rows], [[["read"]]])

    def test_amp_paths_belong_to_the_repository_in_this_threads_initial_workspace(self):
        self.sources.catalog = {"src/a.ts", "src/b.ts"}
        hits = [{"id": key, "updatedAt": 1000} for key in ["T-one", "T-two"]]
        def thread(key, project):
            initial = dict(workingDirectory="file:///workspace/repo/src", trees=[
                dict(uri="file:///workspace/repo", repository=dict(url=f"https://github.com/test/{project}.git")),
                dict(uri="file:///workspace/other", repository=dict(url="git@github.com:test/other.git")),
            ])
            return dict(id=key, created=10, env=dict(initial=initial), messages=[dict(role="assistant", content=[
                dict(type="tool_use", name="edit_file", input=dict(path="/workspace/repo/src/a.ts")),
                dict(type="tool_use", name="edit_file", input=dict(path="/workspace/other/src/a.ts")),
                dict(type="tool_use", name="read", input=dict(path="b.ts")),
            ])])
        with patch("sessions.request", side_effect=[hits, [], thread("T-one", "example"), thread("T-two", "other")]):
            first, second = self.sources.amp()
        self.assertEqual(first.files, {("edit", "src/a.ts"): 1, ("read", "src/b.ts"): 1})
        self.assertEqual(second.files, {})

    def test_local_publication_and_revision_guard(self):
        def git(*args):
            return subprocess.check_output(["git", "-C", self.repo, "-c", "user.name=Test", "-c",
                                            "user.email=test@example.com", "-c", "commit.gpgsign=false", *args], text=True)

        git("init", "-q", "-b", "main")
        git("remote", "add", "origin", "https://github.com/test/example.git")
        (self.repo / "index.ts").write_text("export const foo = 1\n")
        git("add", "index.ts")
        git("commit", "-qm", "First </script>", "-m", "Claude-Session: https://claude.ai/code/session_abc")
        sha = git("rev-parse", "HEAD").strip()
        out = self.home / "custom output"
        environment = dict(os.environ, HOME=str(self.home), KC_OUT=str(out), KC_REPO=str(self.repo), KC_GUIDES="")
        subprocess.run([ROOT / "library", "--local", "update"], check=True, env=environment)
        subprocess.run([ROOT / "library", "--offline", "history"], check=True, env=environment)
        vault = out / "current"
        data = json.loads((out / "history.json").read_text())
        self.assertEqual(data["sources"], [])
        self.assertEqual(data["sessions"][0]["links"], [sha])
        self.assertEqual(data["sessions"][0]["coverage"], "commit")
        self.assertEqual(data["sessions"][0]["files"], [dict(kind="commit", path="index.ts", count=1)])
        self.assertIn("Linked commit", data["sessions"][0]["description"])
        self.assertNotIn("First </script>", (out / "history.html").read_text())
        folder = self.home / ".claude/projects" / re.sub("[^a-zA-Z0-9]", "-", str(self.repo))
        folder.mkdir(parents=True)
        for key in ["a", "b"]:
            event = dict(sessionId=key, timestamp=1000, cwd=str(self.repo), type="assistant", uuid="msg",
                         message=dict(content=[dict(type="text", text="never publish"),
                                               dict(type="tool_use", name="Edit", input={"file_path": "index.ts", "text": "never publish"}),
                                               dict(type="tool_use", name="Bash", input={"command": "bun test private"})]))
            (folder / (key + ".jsonl")).write_text((json.dumps(event) + "\n") * 2)
        profile = dict(roles=[dict(name="Tester", actions=["test"], tools=["changes"], brief="Check it.")],
                       milestones=[dict(commit=sha[:9], note="First change.")])
        data = compile_history(self.repo, vault, out, self.sources, ["claude"], profile, 2)
        worker, = data["workers"]
        self.assertEqual(worker["example"], ["edit", "test"])
        self.assertIn("Check it.", worker["prompt"])
        self.assertEqual((worker["name"], worker["patterns"], worker["roots"], worker["tools"]), ("Tester", 1, 2, ["changes"]))
        self.assertEqual(len(data["patterns"][0]["context"]), 2)
        self.assertEqual(data["milestones"][0]["sha"], sha)
        publish(out, data)
        for name in ["history.json", "history.html", "history-pages.json"]:
            path = out / name
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn("never publish", path.read_text())
            self.assertNotIn("bun test private", path.read_text())
        native = (out / "history-pages.json").read_text()
        self.assertNotIn("session_abc", native)
        self.assertNotIn("claude:a", native)
        self.assertIn("Tester", native)
        supplement = json.loads(native)
        self.assertEqual(supplement["revision"], sha)
        docs = {p["id"]: p for p in supplement["pages"]}
        owner = data["files"]["index.ts"]["page"]
        self.assertIn(owner, {p["id"] for p in json.loads((vault / "pages.json").read_text())})
        work = docs["wiki/history/worker-0.md"]
        case = next(docs[k] for k in work["links"] if k.startswith("wiki/history/session-"))
        refs = {s["reference"] for s in data["sessions"]}
        self.assertIn(case["aliases"], refs)
        self.assertEqual(case["id"], "wiki/history/" + case["aliases"] + ".md")
        self.assertIn(owner, case["links"])
        self.assertIn("index.ts", supplement["prompts"][case["id"]])
        self.assertIn("Example prompt · generated", case["body"])
        steps = supplement["diagrams"][case["id"]]["steps"]
        self.assertEqual(steps[0]["target"], owner)
        self.assertEqual(steps[0]["file"], f"https://github.com/test/example/blob/{sha}/index.ts")
        self.assertEqual(steps[1]["title"], "Run tests")
        for key, diagram in supplement["diagrams"].items():
            self.assertTrue(all(s["target"] in docs[key]["links"] for s in diagram["steps"]))
        guide = dict(page="wiki/concepts/check.md", title="What happens?", first=5, last=7)
        data["files"]["index.ts"]["guides"] = [guide, guide]
        linked = next(p for p in reader_pages(data)["pages"] if p["id"] == case["id"])
        self.assertIn(guide["page"], linked["links"])
        self.assertEqual(linked["body"].count("What happens?"), 1)
        self.assertIn("Edit target · index.ts:5–7", linked["body"])
        bad = out / "evidence.json"
        bad.write_text(json.dumps(dict(revision="0" * 40, minimum=3, roles=[], sessions=[])))
        result = subprocess.run([ROOT / "bin/kc", "processes", vault, bad], capture_output=True)
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
