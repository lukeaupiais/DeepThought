"""Focused port of storage/graph/schema.py: data identity and lookup indexes.

The original label/schema metadata catalogue is not required to persist arbitrary
AnalysisTool records. Composite identity adds explicit immutable snapshot scope.
"""

SCHEMA_QUERIES = (
    "CREATE INDEX deepthought_native_reference IF NOT EXISTS FOR (n:Reference) ON (n.repo_url,n.snapshot_id,n.native_id,n.reference_id)",
    "CREATE INDEX deepthought_native_symbol IF NOT EXISTS FOR (n:Symbol) ON (n.repo_url,n.snapshot_id,n.native_id)",
    (
        "CREATE CONSTRAINT deepthought_node_identity IF NOT EXISTS "
        "FOR (n:GraphNode) REQUIRE (n.repo_url,n.snapshot_id,n.qualified_name) IS UNIQUE"
    ),
    (
        "CREATE CONSTRAINT deepthought_snapshot_identity IF NOT EXISTS "
        "FOR (n:AnalysisSnapshot) REQUIRE (n.repo_url,n.snapshot_id) IS UNIQUE"
    ),
    (
        "CREATE INDEX deepthought_file_path IF NOT EXISTS "
        "FOR (n:File) ON (n.repo_url,n.snapshot_id,n.path)"
    ),
    (
        "CREATE FULLTEXT INDEX code_search IF NOT EXISTS "
        "FOR (n:Symbol) ON EACH [n.name,n.display_name,n.qualified_name,n.docstring]"
    ),
    (
        "CREATE INDEX deepthought_symbol_name IF NOT EXISTS "
        "FOR (n:Symbol) ON (n.repo_url,n.snapshot_id,n.name)"
    ),
    (
        # "What is declared at file:line" is a common first question.
        "CREATE INDEX deepthought_symbol_location IF NOT EXISTS "
        "FOR (n:Symbol) ON (n.repo_url,n.snapshot_id,n.file_path)"
    ),
    (
        "CREATE INDEX deepthought_unresolved_call_name IF NOT EXISTS "
        "FOR (n:UnresolvedCall) ON (n.repo_url,n.snapshot_id,n.name)"
    ),
    (
        # Completeness counts the ambiguous calls naming a subject.
        "CREATE INDEX deepthought_unresolved_call_status IF NOT EXISTS "
        "FOR (n:UnresolvedCall) ON (n.repo_url,n.snapshot_id,n.status)"
    ),
    (
        "CREATE INDEX deepthought_call_name IF NOT EXISTS "
        "FOR ()-[r:CALLS]-() ON (r.name)"
    ),
)


async def setup_schema(driver, *, database="neo4j", await_seconds=30):
    """Create required constraints/indexes; propagate failures to the caller.

    ``await_seconds`` bounds the wait for the indexes to come online (they
    are populated from existing data when a loaded database gets them)."""
    async with driver.session(database=database) as session:
        for query in SCHEMA_QUERIES:
            result = await session.run(query)
            await result.consume()
        result = await session.run(
            "CALL db.awaitIndexes($seconds)", seconds=int(await_seconds)
        )
        await result.consume()


# How each relationship type reads as a sentence, for text query results:
# "<source> <verb> <target>", followed by "at line N" when the link has a line.
# One entry per relationship type the engine writes; a test checks that every
# type in an analyzed graph has one. Keep the verb in the reader's words.
RELATIONSHIP_SENTENCES = {
    "CALLS": "calls",
    "DISPATCHES_TO": "can dispatch to",
    "HAS_UNRESOLVED_CALL": "makes",
    "HAS_SUSPECT_SITE": "writes an unlinked, link-shaped",
    "HAS_LISTING": "holds the literal list",
    "LISTS": "lists",
    "IMPORTS": "imports",
    "INHERITS_FROM": "inherits from",
    "IMPLEMENTS": "implements",
    "REFERENCES": "refers to",
    "CONTAINS": "contains",
    "CONTAINS_REFERENCE": "contains the reference",
    "DEFINES": "defines",
    "DECLARES": "declares",
    "HAS_AST_DECLARATION": "has the syntax-tree declaration",
    "DEPENDS_ON": "depends on",
    "PART_OF": "is part of",
    "REQUIRES": "requires",
    "DEPLOYS": "deploys",
    "REQUESTS": "sends a request to",
    "HANDLES": "handles",
    "PUBLISHES": "publishes to",
    "CONSUMES": "consumes from",
    "USES_CONTRACT_OF": "uses the contract of",
    "READS": "reads",
    "WRITES": "writes",
    "SELECTS": "selects from",
    "GROUPS": "groups",
    "SETS_ENV": "sets the environment variable",
    "READS_ENV": "reads the environment variable",
    "SETS_METADATA": "sets the Kubernetes metadata key",
    "READS_METADATA": "reads the Kubernetes metadata key",
    "CONNECTS_TO": "connects to",
    "USES_DATASTORE": "uses the datastore",
    "ON_DATASTORE": "is a channel on the datastore",
    "INSTANCE_OF": "is an instance of",
    "POSSIBLY_SHARED": "may be the same table as",
    "RAISES": "raises the error code",
    "CATCHES": "reacts to the error code",
    "ADDRESSED_BY": "is addressed by",
    "NAMES_SERVICE": "names the service",
    "SETS_CONFIG": "sets the configuration key",
    "READS_CONFIG": "reads the configuration key",
    "MAPS_TO": "maps to",
    "REFERENCES_TABLE": "references the table",
    "USES_TYPE": "uses the type",
    "USES_FIXTURE": "uses the pytest fixture",
    "USES_DEPENDENCY": "uses the FastAPI dependency",
    "REFERENCES_FUNCTION": "refers to the function",
    "READS_FIELD": "reads the field",
    "WRITES_FIELD": "writes the field",
    "READS_VALUE": "reads the module-level value",
    "WRITES_VALUE": "assigns the module-level value",
    "COPIES_FIELD": "is copied into the field",
    "OWNS": "owns the table its code declares",
    "CHANGED_WITH": "was changed in the same commits as",
    "SHARES_CODE": "holds a copy of code in",
    "HOSTS_TABLE": "runs the database that holds the table",
    "IMPORTS_PACKAGE": "imports the package",
    "USES_PACKAGE": "uses the external package",
    "CARRIES_MESSAGE": "is a message type of",
    "CARRIES": "carries the payload type",
    "HAS_COLUMN": "has the column",
    "HAS_FIELD": "has the field",
    "GENERATED_FROM": "is generated from",
    "READS_COLUMN": "reads the column",
    "WRITES_COLUMN": "writes the column",
    "MAPS_COLUMN": "has a field mapped to the column",
    "SIGNATURE_USES": "names in its signature the type",
}
