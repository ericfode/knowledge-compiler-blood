import json
import re
import shlex
import shutil
import sqlite3
import subprocess
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit


def github(url):
    match = re.fullmatch(r"(?:https://github.com/|git@github.com:|ssh://git@github.com/)([\w.-]+/[\w.-]+)", url)
    return match[1].removesuffix(".git").lower() if match else None


def millis(value):
    if isinstance(value, int):
        return value
    return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)


def day(value):
    return datetime.fromtimestamp(value / 1000, timezone.utc).date().isoformat()


def action(tool, args, labels):
    if not isinstance(tool, str) or not isinstance(args, dict):
        return None
    tool = tool.rsplit("__", 1)[-1].split(".")[-1].lower()
    if tool == "call_mcp_tool":
        tool = args.get("ToolName", "").lower()
        args = args.get("Arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {}
    if tool in labels:
        rules = labels[tool]
        code = args.get("code", "") if isinstance(args, dict) else ""
        for key in re.findall(r"\b\w+\.\w+", str(code)):
            if key in rules:
                return rules[key]
        return rules.get("*")
    if tool in ("edit_file", "write_file", "edit", "write", "patch", "apply_patch", "create_file", "filechange"):
        return "edit"
    if tool in ("read_file", "read", "grep", "glob", "search", "list_directory"):
        return "read"
    if tool in ("subagent", "agent", "invoke_subagent", "create_thread"):
        return "delegate"
    if tool in ("create_pull_request", "merge_pull_request"):
        return "merge" if tool.startswith("merge") else "pull-request"
    if tool not in ("run_command", "bash", "shell_command", "shell", "commandexecution"):
        return None
    command = args.get("command") or args.get("CommandLine") or ""
    if not isinstance(command, str):
        return None
    if re.match(r"^(?:/[^ ]+/)?(?:zsh|bash|sh) -l?c ", command):
        try:
            command = shlex.split(command)[2]
        except (ValueError, IndexError):
            return None
    command = re.sub(r"^(?:[A-Z_][A-Z_0-9]*=\S+\s+)*", "", command.strip())
    for pattern, name in COMMANDS:
        if re.match("(?:" + pattern + r")(?=\s|$|[;&|])", command):
            return name
    return None


COMMANDS = [
    (r"(?:bash )?(?:\./)?(?:blood/)?gate\.sh|bun run ci check", "gate"),
    (r"(?:bash )?(?:\./)?deploy/release\.sh", "release"),
    (r"git (?:-C \S+ )?commit", "commit"),
    (r"git (?:-C \S+ )?push", "push"),
    (r"gh pr create", "pull-request"),
    (r"gh pr merge", "merge"),
    (r"gh pr (?:view|checks|diff|list)|git (?:-C \S+ )?(?:status|diff|show|log)", "review"),
    (r"(?:\S*/)?(?:blood|bun|npm|cargo|go) (?:run )?test|(?:python3? -m )?pytest", "test"),
    (r"(?:\S*/)?(?:blood|bun|npm|cargo) (?:run )?(?:build|check|lint|typecheck)", "check"),
    (r"(?:rg|grep|ls|cat|head|tail|find|sed -n|wc|pwd|nl|git grep)", "read"),
]


class Record:
    def __init__(self, source, key, at, parent="", coverage="metadata"):
        if not re.fullmatch(r"[\w-]{1,128}", key) or (parent and not re.fullmatch(r"[\w-]{1,128}", parent)):
            raise ValueError("Invalid session ID")
        self.id = source + ":" + key
        self.parent = source + ":" + parent if parent else ""
        self.at = millis(at)
        self.coverage = coverage
        self.episodes = []
        self.starts = []
        self.last = None
        self.links = []

    def add(self, at, step):
        if not step:
            return
        time = millis(at)
        if self.last is None or abs(time - self.last) > 1_800_000:
            self.episodes.append([])
            self.starts.append([])
        if not self.episodes[-1] or self.episodes[-1][-1] != step:
            self.episodes[-1].append(step)
            self.starts[-1].append(time)
        self.last = time
        self.coverage = "actions"

    def example(self, steps):
        for episode, starts in zip(self.episodes, self.starts):
            for i, step in enumerate(episode):
                if step == steps[0] and episode[i:i + len(steps)] == steps:
                    end = i + len(steps)
                    return {"date": day(starts[i]), "before": episode[i - 1] if i else "",
                            "after": episode[end] if end < len(episode) else ""}
        raise ValueError("Sequence missing from cited session")


def database(path):
    return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True))


class Sources:
    def __init__(self, repo, trees, origin, labels, home):
        self.repo = repo
        self.trees = set(trees)
        self.origin = github(origin)
        self.labels = labels
        self.home = home
        self.skipped = Counter()

    def codex(self):
        folder = self.home / ".codex"
        with database(folder / "state_5.sqlite") as index, database(folder / "thread_history_1.sqlite") as history:
            for key, cwd, url, source, at in index.execute("SELECT id,cwd,git_origin_url,source,created_at FROM threads"):
                if url and self.origin:
                    if github(url) != self.origin:
                        continue
                elif Path(cwd) not in self.trees and not (
                    Path(cwd).parent.parent == self.home / ".codex/worktrees"
                    and self.home / "src" / Path(cwd).name in self.trees
                ):
                    continue
                info = json.loads(source).get("subagent", {}) if source.startswith("{") else {}
                if info.get("other") == "guardian":
                    self.skipped["codexGuardian"] += 1
                    continue
                row = Record("codex", key, at * 1000, info.get("thread_spawn", {}).get("parent_thread_id"))
                for kind, stamp, text in history.execute(
                    """SELECT item_type, created_at_ms, item_json FROM thread_items
                       WHERE thread_id=? AND item_type IN ('mcpToolCall','commandExecution','fileChange')
                       ORDER BY rollout_ordinal""", (key,)
                ):
                    item = json.loads(text)
                    row.add(stamp, action(item.get("tool", kind), item.get("arguments") or item, self.labels))
                yield row

    def claude(self):
        for tree in sorted(self.trees):
            folder = self.home / ".claude/projects" / re.sub(r"[^a-zA-Z0-9]", "-", str(tree))
            for path in sorted(folder.glob("*.jsonl")):
                row = None
                seen = set()
                with path.open("rb") as lines:
                    for line in lines:
                        try:
                            part = json.loads(line)
                        except ValueError:
                            self.skipped["claudeInvalidLines"] += 1
                            continue
                        if part.get("sessionId") != path.stem or not part.get("timestamp") or part.get("cwd") != str(tree):
                            continue
                        if row is None:
                            row = Record("claude", path.stem, part["timestamp"])
                        if part.get("type") == "assistant" and part.get("uuid") not in seen:
                            seen.add(part.get("uuid"))
                            add_blocks(row, part["timestamp"], part["message"].get("content"), self.labels)
                if row:
                    yield row
                else:
                    self.skipped["claudeUnverified"] += 1

    def antigravity(self):
        folder = self.home / ".gemini/antigravity"
        with database(folder / "conversation_summaries.db") as index:
            entries = list(index.execute("""SELECT conversation_id,workspace_uris,parent_conversation_id,last_modified_time
                                             FROM conversation_summaries"""))
        known = {key for key, uris, _, _ in entries if any(self.workspace(uri) for uri in json.loads(uris or "[]"))}
        while extra := {key for key, uris, parent, _ in entries if parent in known and not json.loads(uris or "[]")} - known:
            known.update(extra)
        for key, _, parent, at in entries:
            if key not in known:
                continue
            row = Record("antigravity", key, at, parent)
            path = folder / "conversations" / (key + ".db")
            if path.is_file():
                with database(path) as db:
                    for (metadata,) in db.execute("SELECT metadata FROM steps WHERE metadata IS NOT NULL ORDER BY idx"):
                        try:
                            data = fields(metadata)
                            time = fields(data[1])[1] * 1000
                            row.at = min(row.at, time)
                            if 4 in data:
                                call = fields(data[4])
                                args = json.loads(call.get(3, b"{}") or b"{}")
                                if isinstance(args, dict):
                                    row.add(time, action(call[2].decode(), args, self.labels))
                        except (IndexError, ValueError, TypeError, KeyError):
                            self.skipped["antigravityUnknownSteps"] += 1
            yield row

    def workspace(self, uri):
        parsed = urlsplit(uri)
        if parsed.scheme != "file" or parsed.netloc:
            return False
        path = Path(unquote(parsed.path))
        if path in self.trees:
            return True
        return any(path.parent == self.home / ".gemini/antigravity/worktrees" / tree.name
                   for tree in self.trees if tree.parent == self.home / "src")

    def amp(self):
        if not self.origin:
            raise ValueError("Amp needs a GitHub origin")
        query = f"repo:github.com/{self.origin} author:me"
        entries = {}
        for archive in ("true", "false"):
            hits = request("amp", "threads", "search", f"{query} archived:{archive}", "--json", "--limit", "100")
            if len(hits) >= 100:
                self.skipped["ampSearchAtLimit"] += 1
            entries.update({item["id"]: item for item in hits})
        for key, hit in entries.items():
            row = Record("amp", key, hit["updatedAt"])
            try:
                thread = request("amp", "threads", "export", key)
            except subprocess.SubprocessError:
                self.skipped["ampUnavailable"] += 1
                yield row
                continue
            if thread["id"] != key:
                raise ValueError("Wrong thread")
            row.at = millis(thread["created"])
            for message in thread["messages"]:
                if message["role"] == "assistant":
                    add_blocks(row, message.get("createdAt") or row.at, message["content"], self.labels)
            yield row

    def opencode(self):
        cli = shutil.which("opencode") or "/Applications/OpenCode.app/Contents/Resources/opencode-cli"
        location = request(cli, "api", "location.get", "--param", f"location[directory]={self.repo}")
        project = location["project"]["id"]
        for session in pages(cli, "session.list", "project=" + project):
            if session["projectID"] != project or (project == "global" and Path(session["location"]["directory"]) not in self.trees):
                continue
            row = Record("opencode", session["id"], session["time"]["created"], session.get("parentID"))
            for message in pages(cli, "session.message.list", "sessionID=" + session["id"]):
                for part in message.get("content", []):
                    if part["type"] == "tool":
                        row.add(message["time"]["created"], action(part["name"], part["state"].get("input") or {}, self.labels))
            yield row


def add_blocks(row, stamp, blocks, labels):
    if isinstance(blocks, list):
        for part in blocks:
            if part.get("type") == "tool_use":
                row.add(stamp, action(part["name"], part.get("input") or {}, labels))


def request(*args):
    return json.loads(subprocess.check_output(args, stderr=subprocess.DEVNULL, timeout=90))


def pages(cli, method, scope):
    seen = set()
    params = ["--param", scope, "--param", "limit=50", "--param", "order=asc"]
    while True:
        page = request(cli, "api", method, *params)
        if not page["data"]:
            return
        yield from page["data"]
        cursor = page["cursor"].get("next")
        if not cursor:
            return
        if cursor in seen:
            raise ValueError("Repeated OpenCode cursor")
        seen.add(cursor)
        params = ["--param", scope, "--param", "cursor=" + cursor]


def fields(data):
    at = 0

    def number():
        nonlocal at
        n = 0
        for shift in range(0, 70, 7):
            byte = data[at]
            at += 1
            n |= (byte & 127) << shift
            if byte < 128:
                return n
        raise ValueError("Invalid varint")

    result = {}
    while at < len(data):
        key, wire = divmod(number(), 8)
        if wire == 0:
            result[key] = number()
        elif wire in (1, 2, 5):
            length = number() if wire == 2 else (8 if wire == 1 else 4)
            if length > len(data) - at:
                raise ValueError("Truncated record")
            result[key] = data[at:at + length]
            at += length
        else:
            raise ValueError("Unknown field")
    return result
