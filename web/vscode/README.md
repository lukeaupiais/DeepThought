# DeepThought system map for VS Code

The [DeepThought viewer](../README.md) inside VS Code: the same drawn levels,
in a panel and a side view beside your code, following the editor's theme.
Every file reference in the panel opens the file at its line in an editor tab.

## Commands

- **DeepThought: Open system map** opens the system of the most recently
  indexed repository (or the one set in `deepthought.viewer.repository`),
  drawn from the top level down.
- **DeepThought: Show the code at the cursor beside it** (also in the
  editor's context menu) opens the side view, which draws the place of the
  code at the cursor.
- **DeepThought: Read the code at the cursor in the Lens** refreshes the
  side view by hand.

## The side view

**DeepThought Lens** in the Explorer side bar follows the cursor. Once the
cursor rests, it draws the code under it at the lowest level where that
code's own links cross a boundary (a call into another service opens the
Service level, a table write the data, a local call stays at Code), with the
trail up to the System always one tap away. Turn off
`deepthought.lens.follow` to update it only by the command above.

## How it connects

The panel asks a local view service for its views. If nothing answers at
`deepthought.viewer.serverUrl` (default `http://127.0.0.1:8765`), the
extension starts `deepthought-graph view` itself, using
`deepthought.viewer.command` and the `DEEPTHOUGHT_NEO4J_*` settings of the
environment VS Code was started in. Its log is in the **DeepThought** output
channel. Requests go from the extension to the service, never from the page,
and the service listens on loopback only.

Plans in the workspace's `.deepthought/plans` folder (or the folder set in
`deepthought.viewer.plans`) can be drawn on the map from the panel's header.

File paths in the graph are relative to the repository root, so open the
repository's root folder as a workspace folder for file links to resolve.

## Build

From `web/`:

```bash
npm ci
npm run build:vscode     # webview bundle into vscode/media, extension into vscode/out
cd vscode && npx @vscode/vsce package   # optional: a .vsix to install
```

To try it without packaging, open `web/vscode` in VS Code and run the
**Run Extension** launch (F5).
