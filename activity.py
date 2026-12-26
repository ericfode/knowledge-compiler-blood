import json
import re
import subprocess
import tempfile
from collections import Counter
from pathlib import Path
from urllib.parse import unquote


ACTIVITY = {
    "read": "Inspect files", "edit": "Edit files", "test": "Run tests", "check": "Check the build",
    "review": "Review Git or pull request history", "commit": "Create a commit", "push": "Push changes",
    "pull-request": "Open a pull request", "merge": "Merge a pull request", "release": "Run the release script",
    "gate": "Run the project checks", "delegate": "Delegate work",
}
KINDS = {"edit": "Edit target", "read": "Read target", "command": "Command reference", "commit": "Linked commit"}


def catalog(vault, summary):
    pages = json.loads((vault / "pages.json").read_text())
    prefix = re.escape(summary["web"]) + r"/(?:blob|tree)/" + re.escape(summary["revision"]) + "/"
    heading = re.compile(r"^## \[.*?\]\((" + prefix + r"([^)]*))\)$", re.M)
    files = {}
    for page in pages:
        if not page["id"].startswith("wiki/sources/"):
            continue
        for address, raw in heading.findall(page["body"]):
            path = unquote(raw)
            if path in files or Path(path).is_absolute() or ".." in Path(path).parts:
                raise ValueError("Invalid source catalog path")
            files[path] = dict(page=page["id"], address=address)
    if len(files) != summary["entries"]:
        raise ValueError("Source catalog does not match the indexed entries")
    titles = {p["id"]: p["title"] for p in pages if p["id"].startswith("wiki/concepts/")}
    for key, refs in json.loads((vault / "sources.json").read_text()).items():
        for ref in refs:
            source = files[ref["path"]]
            source.setdefault("guides", []).append(dict(page=key, title=titles[key], first=ref["first"], last=ref["last"]))
    return files


def changes(repo, rows, files):
    linked = {sha for row in rows.values() for sha in row.links}
    if not linked:
        return
    with tempfile.TemporaryFile(mode="w+") as revisions:
        revisions.writelines(sha + "\n" for sha in sorted(linked))
        revisions.seek(0)
        result = subprocess.check_output(
            ["git", "-C", repo, "diff-tree", "--stdin", "--root", "-r", "--name-only", "-z"],
            stdin=revisions, encoding="utf8", errors="replace", timeout=120)
    touched = {}
    current = None
    for word in result.split("\0"):
        if word in linked:
            current = touched.setdefault(word, [])
        elif current is not None and word in files:
            current.append(word)
    for row in rows.values():
        for sha in row.links:
            for name in touched.get(sha, []):
                row.files["commit", name] += 1
            if not row.flow and touched.get(sha):
                row.subjects[sha]["path"] = touched[sha][0]


def describe(data, rows, profile):
    labels = {**ACTIVITY, **profile.get("activity", {})}
    patterns = {tuple(p["steps"]): p["worker"] for p in data["patterns"]}
    workers = {w["name"]: w for w in data["workers"]}
    for worker in workers.values():
        choices = [steps for steps, name in patterns.items() if name == worker["name"]]
        sequence = next((s for s in choices if not {"read", "review", "query", "inspect"}.intersection(s)), choices[0])
        worker["example"] = list(sequence)
        worker["prompt"] = example(worker, [label(x, labels) for x in sequence])
    for session in data["sessions"]:
        row = rows[session["id"]]
        roles = Counter()
        for episode in row.episodes:
            for i in range(len(episode)):
                for length in range(2, min(4, len(episode) - i) + 1):
                    if worker := patterns.get(tuple(episode[i:i + length])):
                        roles[worker] += 1
        session["workers"] = [w for w, _ in roles.most_common()]
        session["files"] = [dict(kind=k, path=p, count=n) for k in KINDS
                            for (kind, p), n in row.files.most_common() if kind == k]
        flow = [dict(item, title=label(item["action"], labels)) for item in row.flow.values()]
        if not flow:
            flow = [dict(action="commit", kind="commit", **row.subjects[sha]) for sha in reversed(row.links[:8])]
        session["flow"] = flow
        session["description"], session["title"] = summary(session, row, labels)
        role = workers.get(session["workers"][0]) if session["workers"] else None
        session["prompt"] = prompt(session, role, data["project"], labels) if flow else ""


def label(key, labels):
    return labels.get(key, key.replace("-", " ").capitalize())


def summary(session, row, labels):
    parts = []
    title = ""
    for kind, verb in [("edit", "Requested edits to"), ("read", "Requested reads of"),
                       ("command", "Commands referenced")]:
        paths = [f["path"] for f in session["files"] if f["kind"] == kind]
        if not paths:
            continue
        if not title:
            focus = "/".join(Path(paths[0]).parts[-2:])
            title = {"edit": "Edit", "read": "Read", "command": "Inspect"}[kind] + " " + focus
        names = (" and " if len(paths) == 2 else ", ").join(paths[:2])
        rest = f" and {len(paths) - 2} more" if len(paths) > 2 else ""
        parts.append(f"{verb} {names}{rest}.")
    if row.links:
        subject = row.subjects[row.links[0]]["title"]
        title = title or subject
        lead = f"Latest of {len(row.links)} linked commits" if len(row.links) > 1 else "Linked commit"
        parts.append(f"{lead}: {subject}" + ("" if subject.endswith((".", "!", "?")) else "."))
    if row.flow:
        actions = [label(k, labels) for k in row.flow]
        title = title or " → ".join(actions[:2])
        if len(actions) > 1 or not parts:
            parts.append("Recorded activity: " + " → ".join(actions[:5]) + (" …" if len(actions) > 5 else "."))
        if row.results:
            parts.append("Tool status: " + "; ".join(f"{key} · {n} {status}" for (key, status), n in row.results.items()) + ".")
    elif row.links:
        parts.append("Only Git trailers link this session. Tool activity is unavailable.")
    if not parts:
        return "Only session metadata was available. No recognized actions or linked commits.", "Metadata only"
    return " ".join(parts), title


def example(worker, steps):
    plan = " → ".join(steps)
    brief = worker["brief"] or "Explain what each step checks and surface missing evidence."
    return f"{brief} Review this recorded sequence without executing it: {plan}. Cite your evidence and flag any gaps."


def prompt(session, role, project, labels):
    paths = list(dict.fromkeys(f["path"] for f in session["files"]))
    if not session["actions"]:
        return (f"Review commit {session['links'][0][:10]} in {project}. Explain what changed, which behavior it affects "
                "and which test would catch a regression. Cite the diff and flag missing evidence.")
    focus = " and ".join(paths[:2])
    if any(f["kind"] == "edit" for f in session["files"]):
        tests = [p for p in paths[:2] if re.search(r"(?:^|/|[._-])tests?(?:/|[._-])", p)]
        if tests:
            return (f"Review {focus} in {project}. Which behavior does {tests[0]} check? "
                    "Trace it to the implementation and identify a failure case the test misses. Cite the relevant lines.")
        return (f"Review the proposed changes around {focus} in {project}. Explain the behavior at risk and trace it to the caller. "
                "Name a focused test that would catch a regression. Separate verified results from proposed checks.")
    if role and role["brief"] and role["name"] != "unassigned":
        return role["brief"] + (f" Start with {focus}." if focus else "") + " Cite the evidence for each finding."
    if focus:
        return f"Trace how {focus} fits into {project}. Show a caller, the expected behavior and a failure case. Cite file paths."
    steps = " → ".join(label(k, labels) for k in list(session["actions"])[:4])
    return f"Review this {project} workflow: {steps}. Explain what each step would verify and which evidence is missing. Leave state unchanged."
