# DeepThought system map for VS Code

The [DeepThought viewer](../README.md) inside VS Code: the same service map
and inside views, in a panel beside your code, following the editor's theme.
Every file reference in the panel opens the file at its line in an editor tab.

## Commands

- **DeepThought: Open system map** opens the service map of the most recently
  indexed repository (or the one set in `deepthought.viewer.repository`).
- **DeepThought: Show this code in the system map** (also in the editor's
  context menu) opens the file under the cursor from the inside, with the
  declaration at the cursor selected, so you can see what it uses and what
  uses it.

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
