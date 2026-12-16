#!/usr/bin/env bash
# Bulk-load an import set into the database of a Neo4j container.
#
# Use as DEEPTHOUGHT_NEO4J_BULK_IMPORT="tools/neo4j_bulk_import.sh <container>";
# the engine appends the import set's directory and the database name. The
# container is stopped, neo4j-admin imports from the same image with the same
# volumes, and the container is started again (the engine waits for it).
# The engine imports only into a database it found empty, so the server is
# killed rather than shut down: there is nothing to flush, and Neo4j recovers
# its system database on start (a clean shutdown takes about 10 s).
set -euo pipefail
if [ $# -ne 3 ]; then
  echo "usage: $0 <container> <import directory> <database>" >&2
  exit 2
fi
container=$1
directory=$(cd "$2" && pwd)
database=$3
image=$(docker inspect -f '{{.Config.Image}}' "$container")
docker kill "$container" >/dev/null
status=0
docker run --rm --volumes-from "$container" -v "$directory":/import -w /import \
  "$image" neo4j-admin database import full @/import/import.args "$database" || status=$?
docker start "$container" >/dev/null
exit $status
