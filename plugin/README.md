# DeepThought plugin

A plugin that gives agents DeepThought's MCP tools (`deepthought-mcp`) and shows
what they do on a live map beside the chat: each search, file read, edit,
command and planning step, as it happens. It works in Claude Code (the
desktop app's Code tab and the command line), Codex (in the ChatGPT desktop app
and the command line) and Convoy, and in any client that reads a `.mcp.json`
plugin.

## Set up the computer that runs it

1. Get DeepThought with its viewer app:

   ```sh
   git clone https://github.com/lukeaupiais/deepthought.git && cd deepthought
   (cd web && npm ci && npm run build)
   python -m venv .venv && .venv/bin/pip install -e '.[mcp]'
   ln -s "$PWD"/.venv/bin/deepthought-{mcp,graph} ~/.local/bin/
   ```

2. Say where Neo4j is, in `~/.config/deepthought/env` (readable by you only).
   Desktop apps do not read your shell's settings, so a file is the way that
   works for all of them:

   ```sh
   DEEPTHOUGHT_NEO4J_URI=bolt://localhost:7687
   DEEPTHOUGHT_NEO4J_PASSWORD=...
   ```

   `DEEPTHOUGHT_NEO4J_USER` and `DEEPTHOUGHT_NEO4J_DATABASE` default to `neo4j`.
   The same names in the environment win over the file; in Convoy, set them for
   the runner.

3. Index the code you work on: `deepthought-graph index <folder>
   --repository-id <name>`.

When the commands are not on `PATH`, set `DEEPTHOUGHT_MCP` (Claude Code, Convoy)
and `DEEPTHOUGHT_GRAPH` (Convoy) to their full paths.

## What it adds

- **Agents and chats:** DeepThought's MCP tools, and a skill that has the agent
  plan on the map before it writes code.
- **The live map:** a page on this computer, `http://localhost:8790/?live` (the
  next free port for each further folder you work in; a folder keeps its address
  while it can). It shows the folder's chat you last wrote in, and follows every
  step from your first message on, with or without a plan: where the agent is
  looking, what a search found, and the parts it edited. With a plan it also
  shows what the plan changes, what is still open, the decisions, and each part
  ticked off as its code is written. The agent opens it in the app's browser
  pane, or you open the link. Set `DEEPTHOUGHT_PANE=off` to go without,
  `DEEPTHOUGHT_PANE_PORT` for another first port, and `DEEPTHOUGHT_WORKSPACE`
  when the app does not start its servers in the folder you work in.
- **Hooks:** the map learns of the agent's own steps from the app. For each
  one, the app runs `hooks/follow.py` (it needs `python3`), which passes the
  step to the map of the chat's folder, on this computer only. The map keeps names: of
  files, of what was searched for, what the agent says a command is for, the
  first line of your message. It keeps no file's text and no command's output. Codex and ChatGPT ask you once to review
  the hooks before they run; until you trust them (`/hooks` in the command
  line), the map shows DeepThought's own steps only.
- **Code (Convoy):** a System view beside the code. Convoy starts
  `deepthought-graph view --workspaces <folder>` on the folder's runner and
  frames its embedded page, which shows the open folder's system (indexing it
  the first time), opens files in Code when a place is clicked and follows the
  cursor. It needs a folder you trusted in Code.

## Add it

- **Convoy:** Settings > Plugins > Add plugin, Git URL
  `https://github.com/lukeaupiais/deepthought`, subfolder `plugin`. Keep Access
  on **Full access**: the server needs the network to reach Neo4j.
- **Claude Code:** `/plugin marketplace add lukeaupiais/deepthought`, then
  `/plugin install deepthought@deepthought`. From a checkout:
  `claude --plugin-dir path/to/deepthought/plugin`.
- **Codex and ChatGPT:** `codex plugin marketplace add lukeaupiais/deepthought`,
  then `codex plugin add deepthought@deepthought`. The desktop app and the
  command line share the setting.
