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
page. **Linked** shows its neighbors, including pages that link back to it.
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

What the graph means
--------------------

The graph connects guides, components, source pages and the repository
index. A source page groups up to 32 files in a directory. Its diagram
samples calls when available and otherwise describes files. The compiler
uses declarations, imports, test names and lexical call sites to describe
code without depending on comments. Blood and TypeScript/JavaScript get
call extraction. Dynamic calls, overloads and receiver types can be missed
or ambiguous. A link does not establish that a call ran or a test passed.
Binary files, symlinks and submodule pointers are indexed as metadata.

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
