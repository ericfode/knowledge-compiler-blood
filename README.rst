Knowledge Compiler for Blood
============================

Turn a Git commit into a searchable library of source files, tests, diagrams
and narrated guides. The compiler and native Mac reader are written in
`Blood <https://github.com/anomalyco/blood>`_ with
`BloodMagic <https://github.com/voidfab/bloodmagic>`_.
Each library also includes a standalone HTML graph.

Try it on this repository
-------------------------

On Apple silicon macOS, install Blood v0.0.20, Git, Python 3 and
``flock``. The latter is available through Homebrew with ``brew install flock``.
Run these commands from a terminal.

.. code-block:: bash

    git clone https://github.com/ericfode/knowledge-compiler-blood.git
    cd knowledge-compiler-blood
    blood pkg fetch
    ./build
    ./library --local

Open **Why do two page links draw one line?** and select **Diagram**,
then **Play**. The system voice narrates each step. Turn off Voice to
use timed captions. Pausing and resuming speech repeats the current step.

Press **Command-G** to see the graph. Click a dot or label to select a
page. In repositories with two or more Blood packages the graph opens
in **Packages**. Select a package to highlight what it uses and what
uses it. **Linked** shows its neighbors, including source pages and
incoming links. **All pages** shows the whole library.
Drag to pan, scroll to zoom or drag in **3D** to rotate. Double-click to
read a page. **Command-K** searches the index.

Index another project
---------------------

Point the launcher at a trusted Git checkout. Give each project a separate
output folder so its snapshots and refresh history stay together.

.. code-block:: bash

    export KC_REPO="$HOME/src/my-project"
    export KC_OUT="$HOME/.cache/my-project-library"
    ./library --local map
    ./library --offline graph
    ./library --offline query "retry budget"
    ./library --offline expand "retry budget"
    ./library --offline calls retry

``--local`` reads the committed HEAD without fetching. Uncommitted edits
are excluded. ``--offline`` checks the last published snapshot and uses it
without rebuilding. Without either flag, the launcher fetches
``origin/main`` and indexes that revision without changing the working tree.
Use ``./refresh "$KC_REPO" "$KC_OUT" REV`` to select a different commit.

``./library update`` refreshes once. ``./library watch`` polls until stopped
and retries failed refreshes. Set ``KC_INTERVAL`` to change the default
300-second interval. Reopen the reader or reload the HTML to see an update.
No service is installed.

The default output is ``.library/current`` in this checkout. A lock serializes
updates. The compiler reuses records when the path, file mode, object ID
and compiler match. It rebuilds the catalog and checks the evidence before
switching the current symlink. An interrupted refresh leaves the last
complete snapshot available. The launcher keeps a previous generation.
Set ``KC_PRUNE=0`` to retain older generations.

Source links use the detected GitHub origin and the indexed commit.
Set ``KC_WEB=https://github.com/OWNER/REPO`` to override the origin or
``KC_WEB=''`` to disable external links. Local repositories without a
recognized GitHub URL still support browsing, search and diagrams.

Project history and recurring work
----------------------------------

Run ``./library --offline history`` to read Git history for the published
revision. Reopen ``./library --offline reader`` and choose **History**.
Choose **Session examples** or follow a worker's recorded examples. Each
session with evidence has a description, a generated prompt you can copy
and a diagram. The diagram follows the first occurrence of each recognized
action in log order, omitting retries and later repetitions. For sessions
known only through Git it shows the latest eight linked commits or fewer,
oldest first. Days list records without evidence as a count.
A new snapshot hides older history
until you rebuild it. The reader disables Ask Codex on these pages.
Use ``KC_HISTORY_PAGES=''`` to hide them.

Each session source requires explicit selection. For example:

.. code-block:: bash

    ./library --offline history --minimum 4 --profile profile.json \
      --source codex --source claude --source antigravity --source opencode

``--offline`` selects the existing source snapshot. OpenCode uses its
local CLI and service. ``--source amp`` contacts Amp to search and export
your threads (up to 100 active and 100 archived). Codex and Antigravity
use local SQLite stores; Claude Code uses the checkout's JSONL logs.
These adapters depend on the installed versions' formats. Git trailers
can link a session to a commit even without recorded actions. Dates are
UTC. Session coverage is independent of the date of the indexed commit.

An optional profile supplies a display name, per-tool action labels,
ordered worker rules and notes pinned to unambiguous mainline hashes:

.. code-block:: json

    {
      "name": "Example",
      "tools": {"inventory": {"db.stock": "stock", "*": "inspect"}},
      "roles": [{"name": "Reviewer", "actions": ["test"], "brief": "Check a change.", "tools": ["changes"]}],
      "milestones": [{"commit": "abc123456", "note": "Introduced stock tracking."}]
    }

The adapter retains recognized actions, collapsing adjacent repetitions
and splitting gaps over 30 minutes. ``bin/kc processes VAULT FILE`` accepts
JSON with ``revision``, ``minimum`` (default 3 in the launcher, at least 2),
``roles`` (name and actions) and ``sessions`` (id, root and episodes of
action labels). A sequence of two to four steps counts once per independent
root, including its children. The first rule matching any step names the
proposed worker. Groups overlap. Activity shows attempts; results and
deployments require separate evidence.

**Graph → Linked** shows the source catalogs, days, workers and related
sessions around a page. Select a file reference in a session or a diagram
to open its source catalog. With GitHub links enabled the reader brings
the matching file to the top before offering the external link.
When guides cite files in the session, the session links to up to three
of those diagrams with the ranges cited by the guides. The match is at
file level; it does not say which lines the session used.
Source and guide pages link back to recent sessions. A catalog may cover several
files; the session page names the specific paths. A read or edit target
comes from a structured tool field or patch header. Command references
are inferred from literal arguments to recognized commands. Linked commit
files come from the diff of a commit bearing a session trailer. None of
these links proves that a tool succeeded or that the file still has the
same contents. Only paths present in this snapshot are included. Missing
arguments, unknown worktrees, computed paths, renames and deletions can
leave gaps. An optional profile ``activity`` map supplies display text
for action labels used in descriptions and diagrams.

``KC_OUT/history.html`` is a standalone explorer with links from patterns
to example sessions. ``history.json`` contains the same evidence, including
session IDs, file paths, commit subjects and counts. Keep both private.
The compiler omits conversation text, raw commands, diffs and tool output.
Example prompts are suggestions generated locally from recorded actions,
file paths and the project profile. ``history-pages.json`` holds the native
pages and diagrams without session IDs. Only ``KC_INCLUDE_HISTORY=1
./bundle OUTPUT_DIRECTORY`` includes that supplement in a Mac bundle.
Search the native reader for a reference such as ``session-0042`` from
the HTML or JSON report. These numbers belong to one compilation and may
change when more logs are collected.

What the graph means
--------------------

Each Blood package gets a page named by its nearest ``package.blood``.
The page lists its local dependencies, namespaces and directories.
In **Packages**, arrows point from a package to a dependency. Gold arrows
show test-only dependencies. The compiler resolves names and relative
paths within the nearest ``workspace.blood`` membership list. Packages
outside a workspace remain visible. Unresolved local dependencies appear
on their package page without an arrow. External Git and Blood packages
are omitted from the dependency map.

The full graph connects guides, components, source pages and the repository
index. A source page groups up to 32 files in a directory, or up to 512
when the entire directory is binary. Blood source links use unambiguous
namespace references and qualified calls within the same package. Pages
without an explanation keep their call or file overview. The compiler
uses declarations, imports, test names and lexical call sites to describe
code without depending on comments. Blood and TypeScript/JavaScript get
call extraction. Dynamic calls, overloads and receiver types can be missed
or ambiguous. A link does not establish that a call ran or a test passed.
Binary files, symlinks and submodule pointers are indexed as metadata.

AI diagrams
-----------

Each diagram explains a decision, a sequence of events or a feedback loop.
Read the shape and color for the role. A blue circle introduces a signal,
a gold diamond asks a question or states a rule, a mint square shows the
action or yes branch and a violet ring shows the effect or no branch.
The second symbol names the specific operation. For example, a broadcast
means ``emitEvent``, a paper plane means ``sendCommand`` and a lightning
bolt means ``wakePlan``. These names describe behavior and can differ from
the spelling in the source. Search for an operation to select its step.
Choose the citation to inspect the lines behind it.

The following example uses the signed-in Codex CLI. It sends the question,
page title, operation list and up to four excerpts of up to 80 lines each.
Use it only with code you can share. Ordinary refreshes never call a model.

.. code-block:: bash

    ./library --local diagram index.md "What happens if two orders need the same stock?"
    ./library --offline graph

To use diagrams authored by an agent with access to the source, run
``./library --offline import-diagrams batch.json``. Supply an object with
the full commit ID in ``revision`` and an array of ``ideas``. Each idea
has a lowercase slug ``id``, ``title``, ``summary``, ``topic``, ``kind``
(``flow``, ``loop`` or ``branch``), a list of page IDs in ``covers`` and
four ``steps`` in reading order. Each step is an array of title, narration,
repository path, first line, last line and operation. Use one-based
inclusive ranges of up to 55 lines and an operation from ``bin/kc icons``.
For a branch the second step asks a yes/no question. The remaining steps
give the yes and no outcomes respectively.

The launcher saves the validated diagrams and source pins in
``KC_OUT/ideas.json``. Several pages can share one explanation. Assigning
a page to a new idea replaces its previous assignment. Include ``index.md``
to select a starting diagram for the HTML viewer. A changed source blob
withholds the affected guide on refresh. Check the explanation against the
code again before regenerating it. A valid citation alone cannot establish
that the interpretation is correct.

Guides and narration
--------------------

`The example guide <guides/graph-links.json>`_ pins each source to a path,
Git blob ID and inclusive line range. Run ``git rev-parse HEAD:path/to/file``
in the source checkout to get a blob ID. Each step uses a one-based
source number. The compiler withholds a guide when a cited blob changes.
Inspect ``current/report.json`` in your output folder and review the
explanation and narration before repinning. Changes elsewhere can still
affect a claim.

When indexing this tool, the default guide directory is ``guides/``.
Other projects start without hand-authored guides. Set ``KC_GUIDES`` to
a trusted folder of guide JSON files or to an empty string for none.

To export the example as a narrated movie, install FFmpeg with ffprobe.
Run the following from the tool checkout with its default environment.

.. code-block:: bash

    ./library --local update
    ./movie .library/current wiki/concepts/graph-links.md graph-links.mp4
    ./bundle /path/to/an/existing/output/folder

The bundle command creates an ad hoc signed **Blood Library.app** with the
selected snapshot. Launching the app normally opens the embedded copy.
Use the launcher to keep following a project. Keep generated snapshots,
movies and application bundles as private as the sources they describe.

Optional Codex answers
----------------------

**Ask Codex** requires a signed-in Codex CLI. Search, compilation and speech
work without it. Sending a question invokes Codex with the question, up to
6,000 characters from the selected page and up to five bounded code
excerpts from the indexed commit when the checkout is available. Only
submit material you can share. Filtering cannot catch every secret.
Verify answers against the cited files. Cancel stops the local process
but cannot recall text already sent.

Checks and attribution
----------------------

``./build`` checks and lints the three packages, runs their tests, builds
both executables and exercises refresh, launch and a simulated Codex CLI.
An unscoped ``blood check`` also checks dependency benchmarks affected by
`BloodMagic issue 2 <https://github.com/voidfab/bloodmagic/issues/2>`_.
Compare a generated snapshot with the Git tree using
``python3 test/snapshot.py . .library/current``.

This Apache-2.0 project adapts
`Knowledge Compiler <https://github.com/GoogleCloudPlatform/knowledge-compiler>`_.
See `NOTICE <NOTICE>`_ and the `third-party licenses <licenses/>`_.
