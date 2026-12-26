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

from activity import KINDS, catalog, changes, describe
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
                row.subjects[sha] = dict(date=day(at), title=" ".join(title.split())[:190], path="")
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
    sources.catalog = catalog(vault, summary)
    rows = {}
    for name in dict.fromkeys(selected):
        for row in getattr(sources, name)():
            if row.id in rows:
                raise ValueError("Duplicate session")
            rows[row.id] = row
    timeline, count = commits(repo, revision, rows)
    changes(repo, rows, sources.catalog)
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
    data = dict(
        version=1, project=profile.get("name", repo.name), revision=revision, generated=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        library={k: summary[k] for k in ("entries", "tests", "calls", "symbols", "kinds")},
        sources=list(dict.fromkeys(selected)), skipped=sources.skipped, minimum=minimum,
        commits=count, timeline=timeline, milestones=milestones, sessions=sessions, **result,
        files={p: sources.catalog[p] for p in sorted({p for row in rows.values() for _, p in row.files})},
    )
    describe(data, rows, profile)
    for number, session in enumerate((s for s in sessions if s["flow"]), 1):
        session["reference"] = f"session-{number:04}"
    return data


def reader_pages(data):
    pages = []
    diagrams = {}
    prompts = {}
    prefix = "wiki/history/"

    def address(key):
        return key if key.startswith("wiki/") else prefix + key + ".md"

    def clean(value):
        return " ".join(value.split()).replace("[", "(").replace("]", ")")

    def page(key, title, group, lines, links=(), steps=(), prompt=""):
        path = address(key)
        if steps:
            diagrams[path] = dict(title=title, steps=steps)
        if prompt:
            prompts[path] = prompt
        pages.append(dict(id=path, title=title, tags="history\n" + group,
                          aliases=key if key.startswith("session-") else "",
                          headings="\n".join(x[3:] for x in lines if x.startswith("## ")),
                          body="\n\n".join(lines), links=list(dict.fromkeys(address(name) for name in links))))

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
    sessions = {s["id"]: s for s in data["sessions"] if s["flow"]}
    keys = {key: s["reference"] for key, s in sessions.items()}
    sources = data["files"]

    def session_link(identity):
        s = sessions[identity]
        key = keys[identity]
        return f"[{source(identity)} {key[8:]}   ·   {clean(s['title'])}]({key}.md)"

    def session_step(identity):
        s = sessions[identity]
        return dict(title=clean(s["title"]), narration=s["description"], target=address(keys[identity]))

    def sample(items):
        return max(items, key=lambda s: (any(f["kind"] == "edit" for f in s["files"]),
                                        bool(s["files"]), min(len(s["flow"]), 5),
                                        min(sum(bool(a["path"]) for a in s["flow"]), 3),
                                        -abs(len(s["files"]) - 5)))

    def file_lines(entries):
        lines = []
        for f in entries:
            item = sources[f["path"]]
            target = "../../" + item["page"]
            if item["address"].startswith("https://"):
                target += "#" + item["address"]
            lines.append(f"[{KINDS[f['kind']]}   ·   {clean(f['path'])}   × {f['count']}]({target})")
        return lines

    def file_pages(entries):
        return [sources[f["path"]]["page"] for f in entries]

    def citations(entries):
        related = {}
        for f in entries:
            for guide in sources[f["path"]].get("guides", []):
                key = guide["page"]
                label = f"{KINDS[f['kind']]} · {clean(f['path'])}:{guide['first']}–{guide['last']}"
                related.setdefault(key, f"[{clean(guide['title'])}   ·   {label}](../../{key})")
                if len(related) == 3:
                    return related
        return related

    overview = [
        f"{len(data['timeline']):,} mainline commits  ·  {len(data['sessions']):,} session records  ·  {len(roots):,} independent tasks with actions",
        "[Recurring processes and proposed workers](workers.md)",
        "[Session examples, diagrams and prompts](sessions.md)",
        f"Compiled {data['generated'][:10]} UTC. Mainline follows Git’s first parent. Dates alone cannot establish authorship or deployment.",
    ]
    timeline = []
    for change in data["milestones"]:
        overview.extend([f"## {change['date']}   /   {change['sha'][:10]}", change["note"],
                         f"[Browse changes on {change['date']}]({change['date']}.md)"])
        timeline.append(dict(title=change["date"] + " · " + clean(change["title"]), narration=change["note"],
                             target=address(change["date"])))
    page("timeline", data["project"] + " · Development timeline", "timeline", overview,
         ["workers", "sessions", *(c["date"] for c in data["milestones"])], timeline)
    picks = [sample([s for s in reversed(sessions.values()) if source(s["id"]) == origin])
             for origin in sorted({source(identity) for identity in sessions})]
    lines = [
        f"{len(sessions):,} sessions with tool activity or Git evidence. {len(sources):,} files matched the indexed revision.",
        "Choose a session, then use Diagram to step through the work or Graph to explore related code. Each example prompt is generated from the evidence.",
        "## Examples by source", *(session_link(s["id"]) for s in picks),
        "## Browse by day", *(f"[{date}   ·   {len(records[date]):,} session records]({date}.md)" for date in dates),
    ]
    page("sessions", "Session examples", "sessions", lines, [*dates, *(keys[s["id"]] for s in picks)],
         [session_step(s["id"]) for s in picks])
    roles = data["workers"]
    links = [f"worker-{i}" for i in range(len(roles))]
    role_keys = {w["name"]: k for w, k in zip(roles, links)}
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
    page("workers", "Recurring processes", "worker proposals", intro, ["timeline", *links],
         [dict(title=w["name"], narration=w["brief"] or w["prompt"], target=address(k)) for w, k in zip(roles, links)])
    for w, key in zip(roles, links):
        patterns = [p for p in data["patterns"] if p["worker"] == w["name"]]
        lines = [w["brief"], f"{w['roots']:,} independent tasks  ·  {len(patterns):,} recurring sequences"]
        if w["tools"]:
            lines.append("Suggested tools: " + ", ".join(w["tools"]))
        featured = next(p for p in patterns if p["steps"] == w["example"])
        selected = sample([sessions[s] for s in featured["examples"]])
        examples = [keys[selected["id"]]]
        lines.extend(["## Recorded example", " → ".join(featured["steps"]) + f"   ·   {featured['support']} tasks",
                      session_link(selected["id"]), clean(selected["description"]),
                      "## Example prompt · generated", clean(w["prompt"])])
        entries = selected["files"][:3]
        if entries:
            lines.extend(["## Files in the example session", *file_lines(entries)])
        steps = [dict(title=next(f["title"] for f in selected["flow"] if f["action"] == action),
                      narration=f"Step {i} of {len(featured['steps'])} in the sequence recorded across {featured['support']} tasks. Open the example session for context.",
                      target=address(keys[selected["id"]])) for i, action in enumerate(featured["steps"], 1)]
        lines.append("## Most frequent sequences")
        for p in patterns[:12]:
            lines.append(f"{p['support']:,} tasks   ·   " + " → ".join(p["steps"]))
            identity = next((s for s in p["examples"] if keys[s] not in examples), p["examples"][0])
            lines.append(session_link(identity))
            examples.append(keys[identity])
        lines.append("[All worker proposals](workers.md)")
        page(key, w["name"], "proposed worker", lines, ["workers", *examples, *file_pages(entries)], steps, w["prompt"])
    for date in dates:
        rows = records[date]
        actions = [r for r in rows if r["coverage"] == "actions"]
        known = [r["id"] for r in reversed(rows) if r["id"] in keys]
        lines = [f"{len(days[date]):,} mainline commits  ·  {len(rows):,} session records, {len(actions):,} with actions",
                 counts(rows), "Session dates use the earliest available record or linked commit. All dates are UTC.",
                 "[Development timeline](timeline.md)", "## Sessions with evidence", *(session_link(s) for s in known)]
        if len(known) < len(rows):
            lines.append(f"{len(rows) - len(known)} other records contain only metadata.")
        lines.append("## Mainline commits")
        lines.extend(c["sha"][:10] + "   ·   " + clean(c["title"]) for c in days[date])
        page(date, date + " · Changes and sessions", "daily activity", lines, ["timeline", *(keys[s] for s in known)],
             [session_step(s) for s in reversed(known)])
    for identity, session in sessions.items():
        key = keys[identity]
        date = session["date"]
        title = clean(session["title"]) + " · " + source(identity) + " " + key[8:]
        files = session["files"]
        links = [date, *file_pages(files)]
        lines = [clean(session["description"]), f"[{date}   ·   Browse this day]({date}.md)"]
        if session["root"] != identity and session["root"] in keys:
            lines.append("Parent task: " + session_link(session["root"]))
            links.append(keys[session["root"]])
        lines.extend(["## Example prompt · generated", clean(session["prompt"])])
        if related := citations(files):
            lines.extend(["## Diagrams citing the same files", *related.values()])
            links.extend(related)
        if files:
            lines.extend(["## File evidence",
                          "Read and edit targets come from tool fields. Command references are inferred. Git links show files changed by a cited commit.",
                          *file_lines(files[:5])])
        if session["actions"]:
            lines.extend(["## Recorded activity", "   ·   ".join(f"{k} × {n}" for k, n in session["actions"].items()),
                          "Counts group consecutive attempts. Diagram shows each action’s first appearance, in order. A request alone does not establish success."])
        if session["workers"]:
            lines.append("## Related workers")
            for name in session["workers"]:
                lines.append(f"[{clean(name)}]({role_keys[name]}.md)")
                links.append(role_keys[name])
        if session["links"]:
            lines.extend(["## Commit references", "   ·   ".join(sha[:10] for sha in session["links"][:12])])
            if not session["actions"] and len(session["links"]) > len(session["flow"]):
                lines.append(f"The diagram shows the latest {len(session['flow'])} of {len(session['links'])} linked commits in Git log order, oldest first.")
        if len(files) > 5:
            lines.extend(["## More file evidence", *file_lines(files[5:])])
        steps = []
        for step in session["flow"]:
            name = step["path"]
            detail = f" {KINDS[step['kind']]}: {name}." if name else ""
            if not name and step["action"] in ("read", "edit"):
                name = next((f["path"] for f in files if f["kind"] == step["action"]), "")
                if name:
                    detail = f" One {KINDS[step['action']].lower()} during this session was {name}."
            target = sources[name]["page"] if name else address(date)
            if not name:
                detail = " No indexed file was identified for this step."
            cue = dict(title=step["title"] + ("   ·   " + Path(name).name if name else ""),
                       narration=f"{step['date']} · {step['title']}.{detail}", target=target)
            if name and sources[name]["address"].startswith("https://"):
                cue["file"] = sources[name]["address"]
            steps.append(cue)
        group = "session · " + date if session["actions"] else "linked commits · " + date
        page(key, title, group, lines, links, steps, session["prompt"])
    return {"revision": data["revision"], "pages": pages, "diagrams": diagrams, "prompts": prompts}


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
