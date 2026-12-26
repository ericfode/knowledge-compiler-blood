import json
import os
from pathlib import Path
import subprocess
import tempfile
import time


program = Path(__file__).resolve().parents[1] / "ask"
with tempfile.TemporaryDirectory(prefix="kc-ask-test-") as temp:
    folder = Path(temp)
    repo = folder / "sample checkout"
    vault = folder / "sample vault"
    repo.mkdir()
    vault.mkdir()

    def git(*params):
        return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                                        "-c", "commit.gpgsign=false", *params], cwd=repo).decode().strip()

    git("init", "-q")
    (repo / "sample.ts").write_text("before\nexport const sample = 10\nafter\n")
    git("add", ".")
    git("commit", "-qm", "first")
    revision = git("rev-parse", "HEAD")
    blob = git("rev-parse", "HEAD:sample.ts")
    (repo / "sample.ts").write_text("before\nexport const sample = 99\nafter\n")
    git("commit", "-qam", "newer")
    page = "wiki/concepts/test.md"
    web = "https://github.com/example-owner/sample.lib"

    def snapshot(base, target=None):
        url = f"{target or base}/blob/{revision}/sample.ts"
        body = f"# Sample\n\n- [sample.ts]({url}#L2-L2)"
        calls = f"## [sample.ts]({url})\n\nTypeScript · 3 lines · `{blob[:10]}`\n\n- [L2 · sample → read]({url}#L2)"
        (vault / "pages.json").write_text(json.dumps([
            {"id": page, "body": body},
            {"id": "wiki/sources/test.md", "body": calls},
            {"id": "other", "body": "never include unrelated pages"}]))
        (vault / "report.json").write_text(json.dumps({"revision": revision, "web": base}))
        return body

    body = snapshot(web)
    sources = vault / "sources.json"
    refs = {page: [{"path": "sample.ts", "first": 2, "last": 2, "blob": blob}]}
    sources.write_text(json.dumps(refs))

    stub = folder / "fake codex"
    stub.write_text("""#!/usr/bin/env python3
import os, sys, json, time
from pathlib import Path
folder = Path(__file__).parent
argv = sys.argv[1:]
assert argv[0]=='exec' and argv[-1]=='-'
assert not any('QUESTION' in a for a in argv)
assert argv[argv.index('--sandbox')+1]=='read-only'
assert '--ephemeral' in argv and '--ignore-user-config' in argv
assert 'shell_tool' in argv and 'plugins' in argv and 'hooks' in argv
assert 'OPENAI_API_KEY' not in os.environ and 'KC_REPO' not in os.environ
assert not list(Path.cwd().iterdir())
text=sys.stdin.read()
data=json.loads(text[text.index('{'):])
(folder/'request.json').write_text(json.dumps(data))
if data['question']=='stall':
    (folder/'child.pid').write_text(str(os.getpid()))
    time.sleep(60)
if data['question']=='fail':
    print('do not leak logs',file=sys.stderr)
    sys.exit(1)
print('ignore progress')
Path(argv[argv.index('--output-last-message')+1]).write_text("Answer")
""")
    stub.chmod(0o755)
    request = folder / "request.json"
    env = dict(os.environ, KC_CODEX=str(stub), KC_REPO=str(repo), OPENAI_API_KEY="must_not_pass")
    command = [program, vault, page, "-", revision]

    def ask(question, expect=0, cmd=command, **extra):
        result = subprocess.run(cmd, env=dict(env, **extra), input=question, text=True, capture_output=True, timeout=60)
        assert result.returncode == expect, result
        if expect == 0:
            assert result.stdout == "Answer\n" and not result.stderr
            return json.loads(request.read_text())
        assert not result.stdout and result.stderr
        return result.stderr

    question = "QUESTION $(exit 10) --dangerously-bypass-approvals-and-sandbox"
    data = ask(question)
    assert data["question"] == question and data["snapshot"]["text"] == body
    assert data["snapshot"]["excerpts"] == [{"path": "sample.ts", "lines": ["2  export const sample = 10"]}]
    assert "unrelated" not in json.dumps(data)
    source = [program, vault, "wiki/sources/test.md", "-", revision]
    call = ask("read", cmd=source)
    assert call["snapshot"]["excerpts"][0]["lines"][1] == "2  export const sample = 10"
    snapshot("repo:")
    assert ask("read", cmd=source)["snapshot"]["excerpts"] == call["snapshot"]["excerpts"]
    assert ask(question)["snapshot"]["excerpts"] == data["snapshot"]["excerpts"]
    snapshot(web, web.replace(".lib", "-lib"))
    assert "Inconsistent citation" in ask(question, 1)
    assert not ask("read", cmd=source)["snapshot"]["excerpts"]
    for invalid in ("https://example.org/user/project", web + "/..", "https://user@github.com/org/repo"):
        snapshot(invalid)
        assert "Invalid repository URL" in ask(question, 1)
    snapshot(web)
    assert ask("", cmd=[program, vault, page, "simple"])["question"] == "simple"
    assert not ask(question, KC_REPO=str(folder / "missing"))["snapshot"]["excerpts"]
    assert not ask(question, KC_REPO="")["snapshot"]["excerpts"]
    checkout = env.pop("KC_REPO")
    assert not ask(question)["snapshot"]["excerpts"]
    env["KC_REPO"] = checkout
    assert "do not leak logs" not in ask("fail", 1)
    assert "timed out" in ask("stall", 1, KC_ASK_TIMEOUT="1")
    ready = folder / "child.pid"
    ready.unlink(missing_ok=True)
    child = subprocess.Popen([program, vault, page, "stall"], start_new_session=True, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 30
        while not ready.exists() or not ready.stat().st_size:
            assert child.poll() is None, "Helper exited before the mock was ready"
            assert time.monotonic() < deadline, "Mock did not signal readiness"
            time.sleep(.05)
        pid = int(ready.read_text())
        assert os.getpgid(pid) == child.pid
    finally:
        if child.poll() is None:
            child.terminate()
        diagnostic = child.communicate(timeout=15)[1]
    assert b"cancelled" in diagnostic
    request.unlink()
    assert "changed" in ask(question, 1, command[:-1] + [git("rev-parse", "HEAD")])
    assert "missing" in ask(question, 1, [program, vault, "../../sample.ts", "-"])
    assert "credentials" in ask("secret='testtoken'", 1)
    assert "2048" in ask("x" * 2049, 1)
    assert "not found" in ask(question, 1, KC_CODEX=str(folder / "missing"))
    refs[page][0]["blob"] = "0" * 40
    sources.write_text(json.dumps(refs))
    assert "Citation" in ask(question, 1)
    assert not request.exists()
    print("Ask Codex integration tests passed.")
