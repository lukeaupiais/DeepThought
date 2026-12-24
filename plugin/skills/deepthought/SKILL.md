---
name: deepthought
description: Plan a code change with DeepThought before writing it, with the plan drawn on a live map in the browser pane. Use for any change that touches more than one place, and when asked what a change affects, how a system fits together, or to show the live map.
---

# Plan on the map, then write the code

DeepThought's MCP tools answer from a graph of the whole system. The person
follows your steps on a live map in this app's browser pane.

1. **Open the plan** with `editPlan(intent=..., about=[...])`. If the reply
   says the repository is not in the graph, tell the person it needs indexing
   once: `deepthought-graph index <folder> --repository-id <folder name>`.
2. **Show the map once.** The reply gives its address
   (`http://localhost:<port>/?live`).
   - Claude: open it in the browser pane with the browser's `preview_start`
     tool and that `url`.
   - ChatGPT and Codex: open it with the in-app browser (`@Browser`).
   - With no browser you can open, or if it is refused, give the person the
     link and go on. Do not retry, and do not read or click the page: it is
     for the person.
3. **Plan** one decision at a time with `editPlan`: steps with a short `note`
   (a few plain words; the map shows them), and `decide` with your reason for
   places that stay as they are. Go on until `checkPlan` lists nothing open.
   A real choice of behaviour is the person's: ask them.
4. **Write the code** once the plan is agreed. The map ticks each part off as
   you save.
5. **Check it** with `checkPlanImplementation(plan=...)`, and fix what it lists.
