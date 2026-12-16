import os

# Tests patch engine functions and build throwaway workspaces, so kept tool
# outputs (deepthought.evaluation) would only stand in for what a test means
# to run. The tests of reuse turn it back on for themselves.
os.environ.setdefault("DEEPTHOUGHT_REUSE_TOOL_OUTPUTS", "0")
