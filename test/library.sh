#!/usr/bin/env bash
set -euo pipefail

base=$(cd -- "$(dirname -- "$0")/.." && pwd -P)
work=$(mktemp -d "${TMPDIR:-/tmp}/kc-launcher.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
cd -- "$work"
work=$(pwd -P)
tool="$work/port tool"
launch="$tool/library"
export HOME="$work/home" PATH="$work/stubs:$PATH"
unset KC_REPO KC_OUT KC_INTERVAL KC_PRUNE KC_WEB KC_GUIDES
export GIT_AUTHOR_NAME=Test GIT_AUTHOR_EMAIL=t@example.org GIT_COMMITTER_NAME=Test GIT_COMMITTER_EMAIL=t@example.org
mkdir -p "$HOME" stubs
git init -q -b main upstream
publish() {
    printf 'export function %s() { return true }\n' "$1" >upstream/order.ts
    git -C upstream add order.ts
    git -C upstream -c commit.gpgsign=false commit -qm "$1"
}
publish launch
git clone -q upstream "$tool"
mkdir -p "$tool"/{assets,bin}
cp "$base/refresh" "$base/library" "$tool/"
cp "$base/assets/graph.html" "$tool/assets/"
cp "$base/bin/kc" "$tool/bin/"
cat >"$tool/ask" <<'MOCK'
#!/usr/bin/env bash
[[ $1 = "$KC_OUT/current" && $2 = index.md && $3 = - ]] || exit 1
printf '%s %s\n' "$KC_REPO" "$KC_OUT"
MOCK
cat >"$tool/bin/reader" <<'MOCK'
#!/usr/bin/env bash
[[ -s $1/pages.json ]] || exit 1
if [[ $# = 2 && $2 = --graph ]]; then printf 'map %s\n' "$1"; exit 0; fi
[[ $# = 1 ]] || exit 1
printf '%s\n' "$1"
MOCK
cat >stubs/open <<'MOCK'
#!/usr/bin/env bash
[[ $# = 1 && -s $1 ]] || exit 1
printf '%s\n' "$1"
MOCK
cat >stubs/sleep <<'MOCK'
#!/usr/bin/env bash
[[ $1 = 37 ]] || exit 99
[[ -d disconnected ]] || exit 23
mv disconnected upstream
MOCK
chmod +x "$tool/ask" "$tool/bin/reader" stubs/{open,sleep}
"$launch" --help >/dev/null
if "$launch" --offline reader; then exit 1; fi
if "$launch" --offline update; then exit 1; fi
if KC_INTERVAL=0 "$launch" watch; then exit 1; fi
current="$tool/.library/current"
[[ $("$launch") = "$current" ]]
first=$(readlink "$current")
[[ $("$launch" --local ask index.md "What changed?") = "$tool $tool/.library" ]]
[[ $("$launch" map) = "map $current" ]]
[[ $("$launch" --offline map) = "map $current" ]]
[[ $("$launch" graph) = "$current/graph.html" ]]
[[ $(readlink "$current") = "$first" ]]
publish checkFuel
[[ $("$launch" --local query launch) = '['*wiki/sources/*']' ]]
[[ $(readlink "$current") = "$first" ]]
[[ $("$launch" query checkFuel) = '['*wiki/sources/*']' ]]
[[ $("$launch" --offline expand check fuel) = '['*wiki/sources/*']' ]]
[[ $("$launch" --offline duplicate notrelated) = unknown ]]
second=$(readlink "$current")
[[ $second != "$first" ]]
"$launch" --offline lint
publish deliver
mv upstream disconnected
if "$launch" reader >failed; then exit 1; fi
[[ ! -s failed && $(readlink "$current") = "$second" ]]
[[ $("$launch" --offline) = "$current" ]]
if KC_INTERVAL=37 "$launch" watch >log 2>err; then exit 1; else [[ $? = 23 ]]; fi
grep -q 'retrying in 37 seconds' err
grep -q "published $(git -C upstream rev-parse HEAD)" log
[[ ! -d $tool/.library/$first && -d $tool/.library/$second ]]
[[ $("$launch" --offline query deliver) = '['*wiki/sources/*']' ]]
publish unload
KC_PRUNE=0 "$launch" update
[[ -d $tool/.library/$second ]]
git clone -q upstream example
export KC_REPO="$work/example" KC_OUT="custom snapshot"
[[ $("$launch" reader) = "$work/custom snapshot/current" ]]
git -C example remote remove origin
printf 'uncommitted' >example/order.ts
[[ $("$launch" --local query unload) = '['*wiki/sources/*']' ]]
printf 'bad' >"$KC_OUT/current/pages.json"
if "$launch" --offline; then exit 1; fi
"$launch" --local lint
printf 'Launcher integration tests passed\n'
