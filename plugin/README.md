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

## Add it

- **Convoy:** Settings > Plugins > Add plugin, Git URL
  `https://github.com/lukeaupiais/deepthought`, subfolder `plugin`. Keep Access
  on **Full access**: the server needs the network to reach Neo4j.
- **Claude Code:** `claude --plugin-dir path/to/deepthought/plugin`, or add it
  from a marketplace that lists this folder.
