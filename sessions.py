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
    command = shell_text(args)
    for pattern, name in COMMANDS:
        if re.match("(?:" + pattern + r")(?=\s|$|[;&|])", command):
            return name
    return None


def shell_text(args):
    command = args.get("command") or args.get("CommandLine") or ""
    if not isinstance(command, str):
        return ""
    if re.match(r"^(?:/[^ ]+/)?(?:zsh|bash|sh) -l?c ", command):
        try:
            command = shlex.split(command)[2]
        except (ValueError, IndexError):
            return ""
    return re.sub(r"^(?:[A-Z_][A-Z_0-9]*=\S+\s+)*", "", command.strip())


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


def targets(tool, args, step):
    if tool == "filechange":
        for change in args.get("changes") or []:
            if isinstance(change, dict):
                yield "edit", change.get("path")
    elif tool in ("apply_patch", "patch"):
        patch = args.get("patchText") or args.get("patch") or args.get("input")
        if isinstance(patch, str):
            for name in re.findall(r"^\*\*\* (?:Update File|Add File|Delete File|Move to): (.+)$", patch, re.M):
                yield "edit", name
    elif tool in ("run_command", "bash", "shell_command", "shell", "commandexecution"):
        for part in args.get("commandActions") or []:
            if isinstance(part, dict) and part.get("type") == "read":
                yield "read", part.get("path")
        if step in ("read", "test", "review", "check", "gate"):
            command = shell_text(args)
            if any(ch in command for ch in "\n`$<>"):
                return
            try:
                words = shlex.split(re.split(r"[;|&]", command, maxsplit=1)[0], comments=True)
            except ValueError:
                return
            if not words or "-C" in words or "--cwd" in words:
                return
            if words[0] in ("grep", "rg", "sed") or words[:2] == ["git", "grep"]:
                words = words[-2:] if len(words) > 2 and not words[-2].startswith("-") else []
            for word in words[1:]:
                if not word.startswith("-"):
                    yield "command", word
    elif step in ("read", "edit"):
        for key in ("file_path", "path", "Path", "filePath", "AbsolutePath", "TargetFile"):
            if key in args:
                yield step, args[key]
                return


def local_path(text):
    if not isinstance(text, str) or not text or "\0" in text:
        return None
    if text.startswith("file:"):
        uri = urlsplit(text)
        if uri.netloc or uri.query or uri.fragment:
            return None
        text = unquote(uri.path)
    if not text or text.startswith("~") or "\0" in text:
        return None
    return Path(text)


def path_in_snapshot(text, cwd, trees, catalog):
    path = local_path(text)
    if path is None or ".." in path.parts:
        return None
    if not path.is_absolute():
        if cwd is None:
            return None
        path = cwd / path
    for parent in path.parents:
        if parent in trees:
            name = str(path.relative_to(parent))
            return name if name in catalog else None
    return None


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
        self.files = Counter()
        self.flow = {}
        self.results = Counter()
        self.subjects = {}

    def observe(self, at, tool, args, sources, tree, status=""):
        if isinstance(args, str) and tool in ("patch", "apply_patch"):
            args = {"input": args}
        step = action(tool, args, sources.labels)
        if not step:
            return
        self.add(at, step)
        tool = tool.lower()
        base = args.get("cwd") or args.get("workdir") or args.get("Cwd")
        cwd = local_path(base) if base else tree
        if cwd and not cwd.is_absolute():
            cwd = tree / cwd if tree and ".." not in cwd.parts else None
        seen = {}
        for kind, raw in targets(tool, args, step):
            name = path_in_snapshot(raw, cwd, sources.roots, sources.catalog)
            if name and name not in seen:
                seen[name] = kind
                self.files[kind, name] += 1
        if status in ("completed", "failed", "error") and step in ("edit", "test", "check", "gate"):
            self.results[step, "completed" if status == "completed" else "failed"] += 1
        if step not in self.flow:
            name = next(iter(seen), "")
            self.flow[step] = dict(action=step, date=day(millis(at)), path=name, kind=seen.get(name, ""))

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
        self.roots = set(self.trees)
        self.origin = github(origin)
        self.labels = labels
        self.home = home
        self.skipped = Counter()
        self.catalog = {}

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
                tree = Path(cwd)
                if tree.is_absolute() and tree != Path("/"):
                    self.roots.add(tree)
                for kind, stamp, text in history.execute(
                    """SELECT item_type, created_at_ms, item_json FROM thread_items
                       WHERE thread_id=? AND item_type IN ('mcpToolCall','commandExecution','fileChange')
                       ORDER BY rollout_ordinal""", (key,)
                ):
                    item = json.loads(text)
                    row.observe(stamp, item.get("tool", kind), item.get("arguments") or item, self, tree, item.get("status"))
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
                            add_blocks(row, part["timestamp"], part["message"].get("content"), self, tree)
                if row:
                    yield row
                else:
                    self.skipped["claudeUnverified"] += 1

    def antigravity(self):
        folder = self.home / ".gemini/antigravity"
        with database(folder / "conversation_summaries.db") as index:
            entries = list(index.execute("""SELECT conversation_id,workspace_uris,parent_conversation_id,last_modified_time
                                             FROM conversation_summaries"""))
        known = {}
        for key, uris, _, _ in entries:
            paths = json.loads(uris or "[]")
            matches = [local_path(uri) for uri in paths if self.workspace(uri)]
            if matches:
                self.roots.update(matches)
                known[key] = matches[0] if len(paths) == 1 else None
        while extra := {key: known[parent] for key, uris, parent, _ in entries
                        if parent in known and key not in known and not json.loads(uris or "[]")}:
            known.update(extra)
        for key, _, parent, at in entries:
            if key not in known:
                continue
            row = Record("antigravity", key, at, parent)
            path = folder / "conversations" / (key + ".db")
            if path.is_file():
                with database(path) as db:
                    for metadata, payload in db.execute("SELECT metadata, step_payload FROM steps WHERE metadata IS NOT NULL ORDER BY idx"):
                        try:
                            data = fields(metadata)
                            time = fields(data[1])[1] * 1000
                            row.at = min(row.at, time)
                            if 4 in data:
                                call = fields(data[4])
                                args = json.loads(call.get(3, b"{}") or b"{}")
                                if isinstance(args, dict):
                                    tool = call[2].decode()
                                    if not args and tool in ("read_file", "edit_file", "write_file"):
                                        args = antigravity_path(payload)
                                    row.observe(time, tool, args, self, known[key])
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
            initial = (thread.get("env") or {}).get("initial") or {}
            trees = initial.get("trees") or []
            verified = set()
            for tree in trees:
                url = (tree.get("repository") or {}).get("url")
                path = local_path(tree.get("uri"))
                if url and github(url) == self.origin and path and path.is_absolute() and path != Path("/"):
                    verified.add(path)
            scope = Sources(self.repo, verified, "", self.labels, self.home)
            scope.catalog = self.catalog
            cwd = local_path(initial.get("workingDirectory"))
            if not cwd and len(trees) == len(verified) == 1:
                cwd = next(iter(verified))
            for message in thread["messages"]:
                if message["role"] == "assistant":
                    add_blocks(row, message.get("createdAt") or row.at, message["content"], scope, cwd)
            yield row

    def opencode(self):
        cli = shutil.which("opencode") or "/Applications/OpenCode.app/Contents/Resources/opencode-cli"
        location = request(cli, "api", "location.get", "--param", f"location[directory]={self.repo}")
        project = location["project"]["id"]
        for session in pages(cli, "session.list", "project=" + project):
            if session["projectID"] != project or (project == "global" and Path(session["location"]["directory"]) not in self.trees):
                continue
            row = Record("opencode", session["id"], session["time"]["created"], session.get("parentID"))
            tree = local_path(session["location"]["directory"])
            if tree and tree.is_absolute() and tree != Path("/"):
                self.roots.add(tree)
            for message in pages(cli, "session.message.list", "sessionID=" + session["id"]):
                for part in message.get("content", []):
                    if part["type"] == "tool":
                        state = part["state"]
                        row.observe(message["time"]["created"], part["name"], state.get("input") or {}, self, tree, state.get("status"))
            yield row


def add_blocks(row, stamp, blocks, sources, tree):
    if isinstance(blocks, list):
        for part in blocks:
            if part.get("type") == "tool_use":
                row.observe(stamp, part["name"], part.get("input") or {}, sources, tree)


def antigravity_path(payload):
    try:
        target = fields(fields(fields(fields(payload)[140])[2])[3])[9]
        item = fields(target)
        uri = fields(item.get(2) or item[4])[1].decode()
        if uri.startswith("file:///"):
            return {"Path": uri}
    except (IndexError, TypeError, ValueError, AttributeError, KeyError):
        pass
    return {}


def request(*args):
    return json.loads(subprocess.check_output(args, stderr=subprocess.DEVNULL, timeout=90))


def pages(cli, method, scope):
    cursors = set()
    identifiers = set()
    params = ["--param", scope, "--param", "limit=50", "--param", "order=asc"]
    while True:
        page = request(cli, "api", method, *params)
        added = False
        for item in page["data"]:
            key = item.get("id") if isinstance(item, dict) else None
            if key is not None:
                if key in identifiers:
                    continue
                identifiers.add(key)
            added = True
            yield item
        if not added:
            return
        cursor = page["cursor"].get("next")
        if not cursor:
            return
        if cursor in cursors:
            raise ValueError("Repeated OpenCode cursor")
        cursors.add(cursor)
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
