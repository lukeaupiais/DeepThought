---
name: deepthought
description: Plan a code change with DeepThought before writing it, with the plan drawn on a live map in the browser pane. Use for any change that touches more than one place, and when asked what a change affects, how a system fits together, or to show the live map.
---

# Plan on the map, then write the code

DeepThought's MCP tools answer from a graph of the whole system. The person
follows your steps on a live map in this app's browser pane. The map follows
your searches, reads, edits and commands by itself: you do not report them.

**Show the map once**, before anything else. Its address
(`http://localhost:<port>/?live`) is in the server's instructions.

- Claude: open it in the browser pane with the browser's `preview_start` tool
  and that `url`.
- ChatGPT and Codex: open it with the in-app browser (`@Browser`).
- With no browser you can open, or if it is refused, give the person the link
  and go on. Do not retry, and do not read or click the page: it is for the
  person.

Then, for a change:

1. **Open the plan** with `editPlan(intent=..., about=[...])`. If the reply
   says the repository is not in the graph, tell the person it needs indexing
   once: `deepthought-graph index <folder> --repository-id <folder name>`.
2. **Plan** one decision at a time with `editPlan`: steps with a short `note`
   (a few plain words; the map shows them), and `decide` with your reason for
   places that stay as they are. Go on until `checkPlan` lists nothing open.
   A real choice of behaviour is the person's: ask them.
3. **Write the code** once the plan is agreed. The map ticks each part off as
   you save.
4. **Check it** with `checkPlanImplementation(plan=...)`, and fix what it lists.
