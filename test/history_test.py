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

from history import compile_history, publish, root
from sessions import Record, Sources, action, fields, pages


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
                        ('keep','fileChange',1,'{}',1), ('other','fileChange',1,'{}',1)""")
        rows = list(self.sources.codex())
        self.assertEqual([(r.id, r.episodes) for r in rows], [("codex:keep", [["edit", "test"]])])
        self.assertEqual(self.sources.skipped, {"codexGuardian": 1})

    def test_opencode_pagination(self):
        with patch("sessions.request", side_effect=[
            {"data": [1], "cursor": {"next": "abc"}}, {"data": [2], "cursor": {}}
        ]) as fetch:
            self.assertEqual(list(pages("cli", "session.list", "project=demo")), [1, 2])
            args = fetch.call_args.args
            self.assertIn("project=demo", args)
            self.assertIn("cursor=abc", args)
            self.assertNotIn("order=asc", args)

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

    def test_local_publication_and_revision_guard(self):
        def git(*args):
            return subprocess.check_output(["git", "-C", self.repo, "-c", "user.name=Test", "-c",
                                            "user.email=test@example.com", "-c", "commit.gpgsign=false", *args], text=True)

        git("init", "-q", "-b", "main")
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
        self.assertNotIn("First </script>", (out / "history.html").read_text())
        folder = self.home / ".claude/projects" / re.sub("[^a-zA-Z0-9]", "-", str(self.repo))
        folder.mkdir(parents=True)
        for key in ["a", "b"]:
            event = dict(sessionId=key, timestamp=1000, cwd=str(self.repo), type="assistant", uuid="msg",
                         message=dict(content=[dict(type="text", text="never publish"),
                                               dict(type="tool_use", name="Edit", input={"text": "never publish"}),
                                               dict(type="tool_use", name="Bash", input={"command": "bun test private"})]))
            (folder / (key + ".jsonl")).write_text((json.dumps(event) + "\n") * 2)
        profile = dict(roles=[dict(name="Tester", actions=["test"], tools=["changes"], brief="Check it.")],
                       milestones=[dict(commit=sha[:9], note="First change.")])
        data = compile_history(self.repo, vault, out, self.sources, ["claude"], profile, 2)
        self.assertEqual(data["workers"], [dict(name="Tester", patterns=1, roots=2, brief="Check it.", tools=["changes"])])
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
        self.assertEqual(json.loads(native)["revision"], sha)
        bad = out / "evidence.json"
        bad.write_text(json.dumps(dict(revision="0" * 40, minimum=3, roles=[], sessions=[])))
        result = subprocess.run([ROOT / "bin/kc", "processes", vault, bad], capture_output=True)
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
