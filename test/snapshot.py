import json
import re
import subprocess
import sys
from pathlib import Path

repo, vault = map(Path, sys.argv[1:3])
compiled = json.loads((vault / "manifest.json").read_text())
revision = compiled["revision"]
tree = subprocess.check_output(["git", "-C", str(repo), "ls-tree", "-r", "-z", revision])
expected = {}
for row in tree.decode().split("\0")[:-1]:
    meta, path = row.split("\t", 1)
    mode, kind, blob = meta.split(" ")
    expected[path] = (mode, blob)

actual = {f["entry"]["path"]: (f["entry"]["mode"], f["entry"]["blob"]) for f in compiled["files"]}
assert len(actual) == len(compiled["files"]) and expected == actual
pages = {p["id"]: p for p in json.loads((vault / "pages.json").read_text())}
assert set(pages) == {p.relative_to(vault).as_posix() for p in vault.rglob("*.md")}
body = (vault / "graph.html").read_text()
graph = json.loads(re.search('<script id="data" type="application/json">(.*?)</script>', body, re.S)[1])
assert graph["revision"] == revision
assert graph["web"] == json.loads((vault / "report.json").read_text())["web"]
diagrams = json.loads((vault / "diagrams.json").read_text())
assert graph["diagrams"] == diagrams and set(diagrams) == set(pages)
for page, d in diagrams.items():
    assert d["steps"]
    if d.get("kind"):
        assert d["kind"] in {"flow", "loop", "branch"} and len(d["steps"]) == 4
        assert d["topic"] and d["summary"] and d["guide"].startswith("wiki/concepts/")
        assert d == diagrams[d["guide"]]
        assert all(s["operation"] in graph["icons"] for s in d["steps"])
        if d["kind"] == "branch":
            assert d["steps"][1]["title"].endswith("?")
    for step in d["steps"]:
        assert step["narration"].strip()
        if page.startswith("wiki/concepts/"):
            assert step["target"] in pages[page]["body"]
assert {n["id"]: n["markdown"] for n in graph["nodes"]} == {k: v["body"] for k, v in pages.items()}
packages = {k: p["package_info"] for k, p in pages.items() if p.get("package_info")}
nodes = {n["id"]: n for n in graph["nodes"] if n.get("package_name")}
assert set(nodes) == set(packages)
directed = set()
for path, info in packages.items():
    node = nodes[path]
    assert node["package_name"] == info["name"]
    assert 0 <= node["package_x"] <= 1 and 0 <= node["package_y"] <= 1
    assert not set(info["deps"]).intersection(info["test_deps"])
    for field, relation in [("deps", "dependency"), ("test_deps", "test")]:
        for target in info[field]:
            assert target in packages and target != path and target in pages[path]["links"]
            directed.add((path, target, relation))
arrows = [(e["source"], e["target"], e["relation"]) for e in graph["edges"] if e["relation"] != "page"]
assert set(arrows) == directed and len(arrows) == len(directed)
shell = re.sub('<script id="data".*?</script>', '', body, flags=re.S).lower()
assert not any(s in shell for s in ["google", "gemini", "__bloodmagic_styles__", "#4285f4"])
assert "--accent:" in shell and "--panel:" in shell
sources = json.loads((vault / "sources.json").read_text())
for page, refs in sources.items():
    for ref in refs:
        assert ref["blob"] == expected[ref["path"]][1]
        assert f'#L{ref["first"]}-L{ref["last"]}' in pages[page]["body"]
        assert f'/blob/{revision}/' in pages[page]["body"]

if len(sys.argv) == 4:
    clean = Path(sys.argv[3])
    for file in ["graph.html", "diagrams.json", "manifest.json", "pages.json", "sources.json", *pages]:
        assert (vault / file).read_bytes() == (clean / file).read_bytes(), file
print(f"{len(expected)} exact paths and object IDs, {len(pages)} pages, {sum(map(len,sources.values()))} cited ranges at {revision}")
