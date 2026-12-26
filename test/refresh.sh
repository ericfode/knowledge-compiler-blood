#!/usr/bin/env bash
set -euo pipefail

base=$(cd -- "$(dirname -- "$0")/.." && pwd -P)
work=$(mktemp -d "${TMPDIR:-/tmp}/kc-test.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
cd -- "$work"
work=$(pwd -P)
unset KC_REPO KC_OUT KC_INTERVAL KC_PRUNE KC_WEB KC_GUIDES
mkdir -p "port tool"/{guides,assets,bin}
cp "$base/refresh" "port tool/"
printf 'one' >"port tool/assets/graph.html"
cat >"port tool/bin/kc" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
case $1 in
    plan)
        printf 'plan %s\n' "$3" >>log
        while IFS= read -r -d '' row; do
            read -r mode kind hash rest <<<"$row"
            [[ $kind != blob ]] || printf '%s\n' "$hash"
        done <"$2"
        ;;
    compile)
        printf 'compile %s\n' "$6" >>log
        [[ $# = 9 && -d $7 ]]
        shopt -s nullglob
        guides=("$7"/*.json)
        printf 'base %s guides %s\n' "$9" "${#guides[@]}" >>log
        grep -q 'committed' "$4"
        if grep -q 'uncommitted' "$4"; then exit 1; fi
        if [[ ${FAIL:-} = compile ]]; then exit 10; fi
        if [[ ${FAIL:-} = edit ]]; then printf 'changed' >"$8"; fi
        mkdir -p "$5/wiki/sources"
        for file in manifest.json pages.json diagrams.json report.json index.md wiki/sources/note.md; do
            printf '%s\n' "$6" >"$5/$file"
        done
        if [[ ${FAIL:-} != incomplete ]]; then cp "$8" "$5/graph.html"; fi
        ;;
    lint)
        echo lint >>log
        [[ ${FAIL:-} != lint && -s $2/wiki/sources/note.md ]]
        ;;
    *) exit 1 ;;
esac
MOCK
chmod +x "port tool/bin/kc"
export GIT_AUTHOR_NAME=Test GIT_AUTHOR_EMAIL=t@example.org GIT_COMMITTER_NAME=Test GIT_COMMITTER_EMAIL=t@example.org
git init -q -b main upstream
printf 'committed\n' >upstream/example
git -C upstream add example
git -C upstream -c commit.gpgsign=false commit -qm initial
git clone -q upstream repo
printf 'uncommitted\n' >repo/example
run_refresh() { "port tool/refresh" repo "published vault" "$@"; }
current="published vault/current"
run_refresh
first=$(readlink "$current")
first_path="$work/published vault/$first"
grep -Fx 'plan -' log
run_refresh | grep '^unchanged '
[[ $(grep -c '^compile ' log) -eq 1 && $(grep -c '^lint$' log) -eq 2 ]]
printf 'committed again\n' >upstream/example
git -C upstream -c commit.gpgsign=false commit -qam next
sha=$(git -C upstream rev-parse HEAD)
run_refresh --fetch
[[ $(cat "$current/manifest.json") = "$sha" && $(cat repo/example) = uncommitted ]]
grep -Fx "plan $first_path" log
second=$(readlink "$current")
[[ -d $first_path && $second != "$first" ]]
for failed in compile lint incomplete edit; do
    if FAIL=$failed run_refresh HEAD; then exit 1; fi
    [[ $(readlink "$current") = "$second" && $(cat "$current/manifest.json") = "$sha" ]]
done
run_refresh
[[ $(cat "$current/graph.html") = changed ]]
last=$(readlink "$current")
printf '{}' >"port tool/guides/one.json"
run_refresh | grep '^unchanged '
export KC_GUIDES="port tool/guides"
run_refresh
grep -Fx 'base repo: guides 1' log
grep '^plan ' log | tail -n1 | grep -Fx "plan $work/published vault/$last"
printf '\n' >>"port tool/bin/kc"
run_refresh
grep '^plan ' log | tail -n1 | grep -Fx 'plan -'
printf 'tampered' >"$current/pages.json"
run_refresh
grep '^plan ' log | tail -n1 | grep -Fx 'plan -'
[[ $(cat "$current/pages.json") = "$sha" ]]
rm "$current/wiki/sources/note.md"
run_refresh
[[ -f $current/wiki/sources/note.md ]]
last=$(readlink "$current")
mkdir "published vault/kc-abcdefghijkl"
KC_PRUNE=1 run_refresh HEAD
[[ -d "published vault/$last" && ! -d $first_path && -d "published vault/kc-abcdefghijkl" ]]
before=$(grep -c '^compile ' log)
run_refresh &
a=$!
run_refresh &
b=$!
wait "$a"
wait "$b"
[[ $(grep -c '^compile ' log) -eq $((before + 1)) ]]
[[ $(cat "$current/manifest.json") = "$sha" ]]
unset KC_GUIDES
for origin in https://github.com/example/tools.git git@github.com:example/tools.git ssh://git@github.com/example/tools; do
    git -C repo remote set-url origin "$origin"
    run_refresh HEAD
    grep '^base ' log | tail -1 | grep -Fx 'base https://github.com/example/tools guides 0'
    KC_WEB='' run_refresh HEAD
    grep '^base ' log | tail -1 | grep -Fx 'base repo: guides 0'
done
KC_WEB=https://github.com/example/another run_refresh HEAD
grep '^base ' log | tail -1 | grep -Fx 'base https://github.com/example/another guides 0'
userinfo=placeholder-userinfo
for origin in "https://$userinfo@github.com/example/tools.git" "https://github.com/example/tools?$userinfo" https://github.com/../tools; do
    git -C repo remote set-url origin "$origin"
    run_refresh HEAD
    grep '^base ' log | tail -1 | grep -Fx 'base repo: guides 0'
    if KC_WEB=$origin run_refresh HEAD 2>err; then exit 1; fi
    if grep -q "$userinfo" err log; then exit 1; fi
done
git init -q -b main "port tool"
cp upstream/example "port tool/example"
git -C "port tool" add example
git -C "port tool" -c commit.gpgsign=false commit -qm example
"port tool/refresh" "port tool" "port tool/.library" HEAD
"port tool/refresh" "port tool" "port tool/.library" HEAD | grep '^unchanged '
printf 'changed' >"port tool/.library/current/diagrams.json"
"port tool/refresh" "port tool" "port tool/.library" HEAD | grep '^published '
[[ $(cat "port tool/.library/current/diagrams.json") = "$(git -C 'port tool' rev-parse HEAD)" ]]
grep '^base ' log | tail -1 | grep -Fx 'base repo: guides 1'
printf 'Refresh integration tests passed\n'
