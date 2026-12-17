# DeepThought plugin

A plugin that gives agents DeepThought's MCP tools (`deepthought-mcp`). It works
in Convoy and Claude Code, and in any client that reads a `.mcp.json` plugin.

## Set up the computer that runs it

1. Install DeepThought with the `mcp` extra, for example in a virtualenv:
   `python -m venv ~/.venvs/deepthought && ~/.venvs/deepthought/bin/pip install 'deepthought-analysis-engine[mcp] @ git+https://github.com/lukeaupiais/deepthought.git'`
2. Set these in the environment of the process that starts plugins (in Convoy,
   the runner):
   - `DEEPTHOUGHT_NEO4J_URI` and `DEEPTHOUGHT_NEO4J_PASSWORD` (required)
   - `DEEPTHOUGHT_NEO4J_USER` and `DEEPTHOUGHT_NEO4J_DATABASE` (default `neo4j`)
   - `DEEPTHOUGHT_MCP`: the full path of `deepthought-mcp` when it isn't on `PATH`,
     such as `~/.venvs/deepthought/bin/deepthought-mcp`
   - `DEEPTHOUGHT_GRAPH`: the full path of `deepthought-graph` when it isn't on
     `PATH`, for the System view below
3. For the System view, build the viewer app once (`npm ci && npm run build` in
   the repository's `web/` folder) and install DeepThought from that checkout
   in editable mode (`pip install -e '.[mcp]'`), so `deepthought-graph view`
   finds the built app.

## What it adds

- **Agents and chats:** DeepThought's MCP tools.
- **Code (Convoy):** a System view beside the code. Convoy starts
  `deepthought-graph view --workspaces <folder>` on the folder's runner and
  frames its embedded page, which shows the open folder's system (indexing it
  the first time), opens files in Code when a place is clicked and follows the
  cursor. It needs a folder you trusted in Code.

## Add it

- **Convoy:** Settings > Plugins > Add plugin, Git URL
  `https://github.com/lukeaupiais/deepthought`, subfolder `plugin`. Keep Access
  on **Full access**: the server needs the network to reach Neo4j.
- **Claude Code:** `claude --plugin-dir path/to/deepthought/plugin`, or add it
  from a marketplace that lists this folder.
