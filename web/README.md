# DeepThought viewer

A browser view of a stored DeepThought graph. The first view is the **service
map**: one box per component that a build manifest or deploy file declares
(packages, compose services, Kubernetes workloads and services), and one line
per kind and direction of stored link between two boxes. Click a line to see
every stored link behind it, the rule that produced each one, and the code on
both sides of a shared contract. Click a box to list what it uses and what
uses it.

Double-click a box (or use **Open** in its details) to see it from the
inside, one level at a time and by the same rule at every level: a component
or folder shows its child folders and files, a file shows its top-level
declarations, and a declaration shows what it contains. Lines there are the
stored code links (calls, type uses, data access, imports) between the
children, and to the nearest sibling folder, file, declaration or other
component they reach outside. Links to contracts end at contract boxes. The
path at the top leads back up to the service map.

The **Lens** reads one declaration: who calls it and what it calls, the
contracts it shares with code elsewhere (the readers of a table it writes,
the clients of a route it serves), and what depends on it up to the entry
points that run it. In the VS Code extension it follows the cursor; here,
select a declaration in the inside view and press **Lens**.

**Data flow** in the header switches to the contracts components share:
database tables, message destinations, datastores and routes, each drawn once
with the components whose code writes, reads, publishes, consumes, requests or
handles it. Arrows follow the data: into a contract where code writes or
publishes, out of it where code reads or consumes. Columns are drawn as their
tables. Contracts only ever requested or handled (routes) start hidden, since
the service map already draws calls; **only shared** hides contracts a single
component touches. Click a line for the code behind it.

**Follow this field** on a field of a type (inside a component) draws the
path of that one piece of data: the fields code copies it into, the table
columns it is stored in, and the fields generated from the same protobuf
field, each with the components whose code writes it (arrows in) and reads
it (arrows out). The walk goes up to four steps and 40 places in both
directions; any place on it can be followed in turn, and **Back** returns to
the view it was opened from.

Start the viewer with `--plans DIR` to draw a change plan on it. A plan is
the JSON file `deepthought-graph check-plan` reads (typed edits such as
`change_signature`, `rename` or `remove` on declarations, files and
contracts). Pick one in the header: every view then marks each box with the
places it holds that the plan edits, the places that must change with an edit
and no edit covers (**not planned**), and the places another edit covers. The
details panel lists the verdict, each edit and every place with its file and
line. The plan is checked against the snapshot in view and never written to
it.

Put the change beside a plan as `NAME.diff` or `NAME.patch` (a unified diff
from the snapshot in view, such as a pull request's diff) and the plan is
drawn as a **review** of that change: each box shows the planned edits the
diff **done** and **not done**, places **updated** because an edit needed
them, places changed **outside the plan**, and places the graph says must
change with a done edit that the diff **left unchanged**. The comparison is
`deepthought-graph gate-plan`'s; the viewer only places its answer.

Nothing is inferred in the browser. Lines are drawn only from links the engine
stored, and their dash shows the strongest evidence behind them:

| Line | Evidence |
| --- | --- |
| solid | resolved (compiler, indexer or manifest parser) |
| dashed | pattern-matched (an exact known pattern, such as a URL equal to a route) |
| dotted | name-matched (a name or text match only; hidden by default) |

## Run it

```bash
cd web
npm ci
npm run build          # writes ../src/deepthought/view_app
cd ..
deepthought-graph view --open
```

`deepthought-graph view` serves the built app and a read-only JSON API on
`127.0.0.1:8765` (loopback only). It uses the same `DEEPTHOUGHT_NEO4J_*`
settings as the other graph commands and shows the latest complete snapshot of
each indexed repository.

The view state (repository, snapshot, component, folder or file, declaration, selected box or line) lives in the URL
hash, so a copied link reopens the same view.

To make file references clickable, give an editor link template with
`?editor=` or the `deepthought.viewer.editorLink` local-storage key, for example
`vscode://file/home/me/src/shop/{path}:{line}`.

## Develop

```bash
npm run dev            # Vite on :5173, proxies /api to :8765
npm run check          # type check
npm test               # layout tests
```

`src/core` holds the host-independent viewer (React, `@xyflow/react`, ELK
layout in a worker). Hosts supply a `GraphClient` and a `HostBridge`:
`src/shells/standalone` is the browser host, and `src/shells/vscode` with the
extension in [`vscode/`](vscode/README.md) is the VS Code host, and
[`desktop/`](desktop/README.md) puts the standalone app in its own window.

## API

| Path | Returns |
| --- | --- |
| `GET /api/repositories` | latest complete snapshot per repository |
| `GET /api/view/services?repo=&snapshot=` | service map (`deepthought.view/1`) |
| `GET /api/evidence?repo=&snapshot=&kind=&from=&to=` | the stored links behind one line |
| `GET /api/view/inside?repo=&snapshot=&component=[&path=][&symbol=]` | one component, folder, file or declaration from the inside |
| `GET /api/view/inside?...&line=` | the stored links behind one line of that view |
| `GET /api/lens?repo=&snapshot=&path=&line=` | the Lens for the declaration at a file and line |
| `GET /api/view/data?repo=&snapshot=[&line=]` | the data-flow view, or the stored links behind one of its lines |
| `GET /api/view/field?repo=&snapshot=&field=[&line=]` | the path of one field or column, or the stored links behind one of its lines |
| `GET /api/plans`, `GET /api/plan?repo=&snapshot=&plan=` | the plans in `--plans DIR`, and one checked against a snapshot (`plan=` on either view marks its places) |
| `GET /api/locate?repo=&snapshot=&path=[&line=]` | the component, file and top-level declaration a file and line are drawn in |
