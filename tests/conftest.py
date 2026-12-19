import os

# Tests patch engine functions and build throwaway workspaces, so kept tool
# outputs (deepthought.evaluation) would only stand in for what a test means
# to run. The tests of reuse turn it back on for themselves.
os.environ.setdefault("DEEPTHOUGHT_REUSE_TOOL_OUTPUTS", "0")

# Rows a snapshot read keeps are shared by every read asking for them
# (deepthought.query.blast_radius): tests hand them out read-only, so code
# changing one fails where it does.
os.environ.setdefault("DEEPTHOUGHT_FROZEN_ROWS", "1")
# Tests read no snapshot store a server left on this machine, and leave none.
os.environ.setdefault("DEEPTHOUGHT_SNAPSHOT_STORE", "off")
