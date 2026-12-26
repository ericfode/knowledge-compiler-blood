import argparse
import fcntl
import json
import os
import re
import subprocess
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from sessions import Record, Sources, day


ROOT = Path(__file__).resolve().parent
TRAILER = re.compile(r"^(?:Claude-Session: https://claude\.ai/code/(session_[\w-]+)|Amp-Thread-ID: https://ampcode\.com/threads/(T-[\w-]+))\s*$", re.M)


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args], encoding="utf8", errors="replace")


def commits(repo, revision, rows):
    main = set(git(repo, "rev-list", "--first-parent", revision).splitlines())
    log = git(repo, "log", "-z", "--format=%H%x00%ct%x00%s%x00%b", revision).split("\0")
    timeline = []
    for i in range(0, len(log) - 1, 4):
        sha, stamp, title, body = log[i:i + 4]
        at = int(stamp) * 1000
        if sha in main:
            match = re.match(r"Merge pull request (#\d+)", title)
            if match and body.strip():
                title = body.strip().splitlines()[0] + " " + match[1]
            timeline.append({"sha": sha, "date": day(at), "title": " ".join(title.split())[:190]})
        for claude, amp in TRAILER.findall(body):
            ref = Record("claude-web" if claude else "amp", claude or amp, at, coverage="commit")
            row = rows.setdefault(ref.id, ref)
            if row.coverage == "commit":
                row.at = min(row.at, at)
            if sha not in row.links:
                row.links.append(sha)
    return timeline, (len(log) - 1) // 4


def root(row, rows):
    seen = set()
    while row.parent:
        if row.id in seen:
            raise ValueError("Session parent cycle")
        seen.add(row.id)
        if row.parent not in rows:
            return row.parent
        row = rows[row.parent]
    return row.id


def compile_history(repo, vault, folder, sources, selected, profile, minimum):
    summary = json.loads((vault / "report.json").read_text())
    revision = summary["revision"]
    rows = {}
    for name in dict.fromkeys(selected):
        for row in getattr(sources, name)():
            if row.id in rows:
                raise ValueError("Duplicate session")
            rows[row.id] = row
    timeline, count = commits(repo, revision, rows)
    sessions = []
    inputs = []
    for row in sorted(rows.values(), key=lambda r: (r.at, r.id)):
        identity = {"id": row.id, "root": root(row, rows)}
        steps = Counter(step for episode in row.episodes for step in episode)
        sessions.append(dict(identity, date=day(row.at), coverage=row.coverage, actions=dict(steps), links=row.links))
        if steps:
            inputs.append(dict(identity, episodes=row.episodes))
    roles = {role["name"]: role for role in profile.get("roles", [])}
    if len(roles) != len(profile.get("roles", [])) or any(not name.strip() for name in roles):
        raise ValueError("Worker names must be unique and nonempty")
    evidence = dict(revision=revision, minimum=minimum, sessions=inputs,
                    roles=[dict(name=name, actions=role["actions"]) for name, role in roles.items()])
    with tempfile.NamedTemporaryFile(dir=folder, mode="w") as file:
        json.dump(evidence, file)
        file.flush()
        result = json.loads(subprocess.check_output([ROOT / "bin/kc", "processes", vault, file.name]))
    for worker in result["workers"]:
        role = roles.get(worker["name"], {})
        worker.update(brief=role.get("brief", ""), tools=role.get("tools", []))
    for pattern in result["patterns"]:
        pattern["context"] = [rows[key].example(pattern["steps"]) for key in pattern["examples"]]
    milestones = []
    for item in profile.get("milestones", []):
        hits = [c for c in timeline if c["sha"].startswith(item["commit"])]
        if len(hits) == 1:
            milestones.append(dict(hits[0], note=item["note"]))
    return dict(
        version=1, project=profile.get("name", repo.name), revision=revision, generated=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        library={k: summary[k] for k in ("entries", "tests", "calls", "symbols", "kinds")},
        sources=list(dict.fromkeys(selected)), skipped=sources.skipped, minimum=minimum,
        commits=count, timeline=timeline, milestones=milestones, sessions=sessions, **result,
    )


def reader_pages(data):
    pages = []
    prefix = "wiki/history/"

    def page(key, title, group, lines, links=()):
        pages.append(dict(id=prefix + key + ".md", title=title, tags="history\n" + group,
                          aliases="", headings="\n".join(x[3:] for x in lines if x.startswith("## ")),
                          body="\n\n".join(lines), links=[prefix + name + ".md" for name in links]))

    def source(key):
        return key.partition(":")[0]

    def counts(rows):
        total = Counter(source(r["id"]) for r in rows)
        return "  ·  ".join(f"{name} {n:,}" for name, n in total.most_common())

    days = defaultdict(list)
    records = defaultdict(list)
    for change in data["timeline"]:
        days[change["date"]].append(change)
    for session in data["sessions"]:
        records[session["date"]].append(session)
    dates = sorted(set(days) | set(records), reverse=True)
    roots = {r["root"] for r in data["sessions"] if r["coverage"] == "actions"}
    overview = [
        f"{len(data['timeline']):,} mainline commits  ·  {len(data['sessions']):,} session records  ·  {len(roots):,} independent tasks with actions",
        f"Compiled {data['generated'][:10]} UTC. Mainline follows Git’s first parent. Dates alone cannot establish authorship or deployment.",
        "[Recurring processes and proposed workers](workers.md)",
    ]
    for change in data["milestones"]:
        overview.extend([f"## {change['date']}   /   {change['sha'][:10]}", change["note"],
                         f"[Browse changes on {change['date']}]({change['date']}.md)"])
    page("timeline", data["project"] + " · Development timeline", "timeline", overview,
         ["workers", *(c["date"] for c in data["milestones"])])
    roles = data["workers"]
    links = [f"worker-{i}" for i in range(len(roles))]
    intro = [
        f"{len(data['patterns']):,} sequences appeared in at least {data['minimum']} independent tasks each.",
        "These proposals describe observed tool attempts. Tasks may support several roles. No worker runs here.",
        "## Proposed workers",
        *(f"[{w['name']}   ·   {w['roots']:,} tasks   ·   {w['patterns']:,} sequences]({k}.md)" for w, k in zip(roles, links)),
        "## Evidence",
        counts(data["sessions"]) or "No session records.",
        "Each sequence has two to four recognized steps. Adjacent retries collapse and gaps over 30 minutes split the record. A task and its delegated sessions count once per sequence. The first matching rule assigns the role.",
        "[Development timeline](timeline.md)",
    ]
    page("workers", "Recurring processes", "worker proposals", intro, ["timeline", *links])
    for w, key in zip(roles, links):
        patterns = [p for p in data["patterns"] if p["worker"] == w["name"]]
        lines = [w["brief"], f"{w['roots']:,} independent tasks  ·  {len(patterns):,} recurring sequences"]
        if w["tools"]:
            lines.append("Suggested tools: " + ", ".join(w["tools"]))
        lines.append("## Most frequent sequences")
        for p in patterns[:12]:
            lines.append(f"{p['support']:,} tasks   ·   " + " → ".join(p["steps"]))
            lines.append("Examples: " + "  ·  ".join(f"{source(s)} {e['date']}" for s, e in zip(p["examples"][:3], p["context"])))
        lines.append("[All worker proposals](workers.md)")
        page(key, w["name"], "proposed worker", lines, ["workers"])
    for date in dates:
        rows = records[date]
        actions = [r for r in rows if r["coverage"] == "actions"]
        lines = [f"{len(days[date]):,} mainline commits  ·  {len(rows):,} session records, {len(actions):,} with actions",
                 counts(rows), "Session dates use the earliest available record or linked commit. All dates are UTC.",
                 "[Development timeline](timeline.md)", "## Mainline commits"]
        lines.extend(c["sha"][:10] + "   ·   " + c["title"].replace("](", "] (") for c in days[date])
        page(date, date + " · Changes and sessions", "daily activity", lines, ["timeline"])
    return {"revision": data["revision"], "pages": pages}


def publish(folder, data):
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    page = (ROOT / "assets/history.html").read_text().replace("__HISTORY__", payload.replace("<", "\\u003c"))
    with tempfile.TemporaryDirectory(dir=folder) as stage:
        for name, text in [("history.html", page), ("history-pages.json", json.dumps(reader_pages(data))), ("history.json", payload)]:
            output = Path(stage) / name
            output.write_text(text)
            output.chmod(0o600)
            os.replace(output, folder / name)


def main():
    parser = argparse.ArgumentParser(description="Compile Git history and optional scoped session activities.")
    parser.add_argument("--source", action="append", default=[], choices=["codex", "claude", "antigravity", "opencode", "amp"])
    parser.add_argument("--minimum", type=int, default=3)
    parser.add_argument("--profile", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    repo = Path(os.environ["KC_REPO"]).resolve()
    folder = Path(os.environ["KC_OUT"]).resolve()
    profile = json.loads(args.profile.read_text()) if args.profile else {}
    trees = [Path(x[9:]) for x in git(repo, "worktree", "list", "--porcelain", "-z").split("\0") if x.startswith("worktree ")]
    remote = git(repo, "remote").splitlines()
    origin = git(repo, "remote", "get-url", "origin").strip() if "origin" in remote else ""
    sources = Sources(repo, trees, origin, profile.get("tools", {}), Path.home())
    with (folder / ".kc.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = compile_history(repo, (folder / "current").resolve(), folder, sources, args.source, profile, args.minimum)
        publish(folder, data)
    print(f"{len(data['timeline'])} mainline commits, {len(data['sessions'])} session records, "
          f"{len(data['patterns'])} recurring sequences, {len(data['workers'])} groups")
    print(folder / "history.html")


if __name__ == "__main__":
    main()
