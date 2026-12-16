# DeepThought viewer

A browser view of a stored DeepThought graph, drawn the way engineers sketch
a system: a few boxes per picture, one level at a time (System, Area,
Service, Folder, Code), with the trail back up always in view. The first page
draws the system from the top; `?panel&repo=&snapshot=&path=&line=` draws the
side panel for one line of code, as an editor shows it beside the code. The
levels, the rules that build each picture and the evidence behind them are
in [docs/viewer-levels.md](../docs/viewer-levels.md); how a plan reads on the
pictures is in [docs/plan-vocabulary.md](../docs/plan-vocabulary.md).

Nothing is inferred in the browser: lines are drawn only from links the
engine stored.

## Run it

```bash
cd web
npm ci
npm run build          # writes ../src/deepthought/apps/viewer/app
cd ..
deepthought-graph view --open
```

`deepthought-graph view` serves the built app and a read-only JSON API on
`127.0.0.1:8765` (loopback only). It uses the same `DEEPTHOUGHT_NEO4J_*`
settings as the other graph commands and shows the latest complete snapshot of
each indexed repository.

To make file references clickable, give an editor link template with
`?editor=` or the `deepthought.viewer.editorLink` local-storage key, for example
`vscode://file/home/me/src/shop/{path}:{line}`.

## Develop

```bash
npm run dev            # Vite on :5173, proxies /api to :8765
npm run check          # type check
npm test               # unit tests
```

`src/core` holds the host-independent viewer (React, ELK layout in a
worker). Hosts supply a `GraphClient` and a `HostBridge`:
`src/shells/standalone` is the browser host, and `src/shells/vscode` with the
extension in [`vscode/`](vscode/README.md) is the VS Code host, and
[`desktop/`](desktop/README.md) puts the standalone app in its own window.
`src/shells/embedded` is for any app that frames the viewer (see below).

## Embed it in another app

`npm run build` also builds the embedded shell, served at
`/embedded/index.html?host=ORIGIN[&repo=]`. Frame that page and pass your
page's origin as `host`; the two then talk by `window.postMessage`, and only
with that origin:

| Message | Direction | Meaning |
| --- | --- | --- |
| `{type: 'deepthought.ready'}` | viewer → host | the viewer is listening |
| `{type: 'deepthought.openFile', path, line}` | viewer → host | open this repository path at this line |
| `{type: 'deepthought.cursor', path, line}` | host → viewer | the host's cursor moved; the picture follows it |

Paths are relative to the indexed repository's root. Without `host` the page
is the plain viewer and shows file paths instead of opening them.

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
