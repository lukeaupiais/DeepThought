"""Port of the original FastMCP tools over the shared graph query service.

The optional MCP transport contains no Cypher construction or extraction logic.
The three original tool names are preserved; queryGraph adapts the original
HTTP Cypher capability. The call, base type, member/owner, impact, import, reference, implementation,
dependency and explainEdge
tools expose the ported repository queries with each edge's evidence type and rule. It runs on stdio; raw Cypher is opt-in and
requires a dedicated snapshot database and database-enforced read-only access.
At startup the server reads what the stored graph holds (``graph_map``) and
sends it as its instructions, so the agent knows before its first call which
languages, edges, services and contracts are in the graph, and which are not.
"""

import asyncio
from contextlib import asynccontextmanager
import os
from typing import Annotated, Literal

from .graph_cli import connection_settings, query_observer, workspace_setting


# Sent when the graph could not be read at startup.
FALLBACK_INSTRUCTIONS = (
    "DeepThought answers questions from a code graph. Call listSnapshots and "
    "describeSnapshot to see what it holds. For what a change can reach, call "
    "getBlastRadius first."
)

# The layer-by-layer planning workflow, as an MCP prompt.
PLAN_A_CHANGE = (
    "Plan this change without editing any code: {change}\n\n"
    "1. Open a plan with openPlan on the latest complete snapshot.\n"
    "2. Contracts and services first: find the routes, RPCs, topics and "
    "tables the change touches (searchContracts) and add an edit for each "
    "with addPlanEdit. Read each answer: close every new gap at this layer "
    "before going on.\n"
    "3. Components and files next: add edits for the files and packages "
    "that serve or call those contracts, again closing new gaps.\n"
    "4. Declarations last: add an edit for every remaining forced place. "
    "Follow each answer's next step. When coverage says the graph is not "
    "complete here, search the code for the names it lists and add edits "
    "for real users, or accept them as blind spots.\n"
    "For a migration or a replacement, start from the top: add a replace "
    "edit for the old contract or declaration with its replacement, then "
    "close its gaps layer by layer as above.\n"
    "5. Finish with reviewPlan and report its verdict, open gaps, blind "
    "spots, risks and waves (expand, migrate by component, contract) with "
    "the plan."
)


async def startup_instructions(timeout=30):
    """The map of what the database's graph holds (``graph_map``), which the
    server sends to the client as its instructions before the first call."""
    from .graph_map import graph_map
    from .graph_queries import GraphQueryService
    from .storage.graph.connection import Neo4jConnectionManager

    settings = connection_settings()
    manager = Neo4jConnectionManager(**settings)
    driver = await manager.connect()
    try:
        service = GraphQueryService(
            driver, database=settings["database"], workspace=workspace_setting()
        )
        return await asyncio.wait_for(
            graph_map(
                service,
                query_tool=os.environ.get("DEEPTHOUGHT_ALLOW_DATABASE_SCOPE_CYPHER")
                == "1",
                timeout=timeout,
            ),
            timeout,
        )
    finally:
        await manager.close()


def create_server(instructions=None):
    from mcp.server.fastmcp import Context, FastMCP
    from mcp.types import CallToolResult, TextContent
    import pydantic_core
    from pydantic import Field
    from .graph_queries import GraphQueryService
    from .storage.graph.connection import Neo4jConnectionManager

    @asynccontextmanager
    async def lifespan(server):
        settings = connection_settings()
        manager = Neo4jConnectionManager(**settings)
        driver = await manager.connect()
        service = GraphQueryService(
            driver,
            database=settings["database"],
            observer=query_observer(),
            workspace=workspace_setting(),
        )
        # Warm the page cache while the client starts up; questions do not
        # wait for it.
        warming = asyncio.create_task(service.warm())
        try:
            yield service
        finally:
            warming.cancel()
            await manager.close()

    server = FastMCP(
        "DeepThought",
        instructions=instructions or FALLBACK_INSTRUCTIONS,
        lifespan=lifespan,
    )

    @server.tool()
    async def getCodeContext(
        file_path: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        line_number: int | None = None,
        definition_id: str | None = None,
        native_symbol: str | None = None,
        source_offset: Annotated[int, Field(ge=0, le=2_000_000)] = 0,
        max_source_characters: Annotated[int, Field(ge=0, le=8192)] = 1200,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """Get stored declarations at a file/line with their source and relationships.

        Each declaration's source is paged: max_source_characters code points
        from source_offset, out of source_characters.
        """
        return await ctx.request_context.lifespan_context.get_code_context(
            file_path,
            repository_id,
            snapshot_id=snapshot_id,
            line_number=line_number,
            definition_id=definition_id,
            native_symbol=native_symbol,
            source_offset=source_offset,
            max_source_characters=max_source_characters,
            limit=max_elements,
        )

    @server.tool()
    async def getFileStructure(
        file_path: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """Get indexed files/declaration counts for a path prefix."""
        return await ctx.request_context.lifespan_context.get_file_structure(
            file_path,
            repository_id,
            snapshot_id=snapshot_id,
            limit=max_elements,
        )

    @server.tool()
    async def searchCodeElements(
        query: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """Search declarations by name; empty selects declarations.

        A query that is one identifier also finds the members it names
        (``Flags`` finds ``Command.Flags``), listed first with
        ``name_match``; other hits come from the code_search fulltext index.
        """
        return await ctx.request_context.lifespan_context.search_elements(
            query,
            repository_id,
            snapshot_id=snapshot_id,
            limit=max_elements,
        )

    @server.tool()
    async def listSnapshots(
        repository_id: str,
        ctx: Context,
        commit: str | None = None,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """List complete snapshots of a repository and the commits each came from."""
        return await ctx.request_context.lifespan_context.list_snapshots(
            repository_id, commit=commit, limit=max_elements
        )

    @server.tool()
    async def describeSnapshot(
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
    ) -> dict:
        """Describe one complete snapshot: its capabilities, analysis status,
        content hash, publishing tool, completion time and commits."""
        return await ctx.request_context.lifespan_context.describe_snapshot(
            repository_id, snapshot_id=snapshot_id
        )

    @server.tool()
    async def diffSnapshots(
        repository_id: str,
        base_snapshot_id: str,
        head_snapshot_id: str,
        ctx: Context,
        changes: list[
            Literal[
                "nodes.added",
                "nodes.removed",
                "nodes.changed",
                "edges.added",
                "edges.removed",
            ]
        ]
        | None = None,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """Count and list nodes and edges added, removed or changed between snapshots."""
        return await ctx.request_context.lifespan_context.diff_snapshots(
            repository_id,
            base_snapshot_id=base_snapshot_id,
            head_snapshot_id=head_snapshot_id,
            changes=changes,
            limit=max_elements,
        )

    Evidence = list[Literal["resolved", "pattern_matched", "name_matched"]] | None
    Roles = list[Literal["test", "example", "generated"]] | None
    ContractKind = (
        Literal[
            "Datastore",
            "DbColumn",
            "DbTable",
            "GraphqlField",
            "GrpcMethod",
            "HttpRoute",
            "MessageDestination",
        ]
        | None
    )

    @server.tool()
    async def getFunctionCallers(
        qualified_name: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        evidence_types: Evidence = None,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """Get stored CALLS edges into a declaration, and REFERENCES_FUNCTION edges from where it is passed as a value (a handler, callback or middleware), each with evidence and rule. ``qualified_name`` may instead be a place, ``file:line``: the declaration named on that line, or else the innermost one around it."""
        return await ctx.request_context.lifespan_context.get_function_callers(
            qualified_name,
            repository_id,
            snapshot_id=snapshot_id,
            evidence_types=evidence_types,
            limit=max_elements,
        )

    @server.tool()
    async def getFunctionCalls(
        qualified_name: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        evidence_types: Evidence = None,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """Get stored CALLS edges out of a declaration, and REFERENCES_FUNCTION edges to the functions it passes as values, each with evidence and rule. ``qualified_name`` may instead be a place, ``file:line``: the declaration named on that line, or else the innermost one around it."""
        return await ctx.request_context.lifespan_context.get_function_calls(
            qualified_name,
            repository_id,
            snapshot_id=snapshot_id,
            evidence_types=evidence_types,
            limit=max_elements,
        )

    @server.tool()
    async def getImpact(
        qualified_name: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        max_depth: Annotated[int, Field(ge=1, le=5)] = 3,
        evidence_types: Evidence = None,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
        offset: Annotated[int, Field(ge=0, le=100_000)] = 0,
        exclude_roles: Roles = None,
        change: Literal["signature", "behaviour"] = "signature",
    ) -> dict:
        """Get what depends on a declaration and its members, transitively.

        Follows CALLS, REFERENCES_FUNCTION (where it is passed as a value),
        INHERITS_FROM, IMPLEMENTS, DISPATCHES_TO (Go interface methods to
        implementations) and REQUESTS backwards and
        HANDLES forwards, so callers of a changed HTTP handler's route in
        other services count; each dependent has its depth, its path's edges
        and the path's weakest evidence. A truncated list continues with
        ``offset`` set to its ``next_offset``.

        Each dependent's ``impact`` is ``direct`` (depth 1: it uses the
        declaration itself, so a signature change may need an edit there) or
        ``transitive`` (re-test it); ``source_roles`` marks tests,
        examples and generated files, and ``exclude_roles`` leaves those
        roles out before paging.
        Each dependent's ``action`` says what the ``change`` needs of it: for
        a ``signature`` change, ``must_change`` at depth 1 and ``retest``
        deeper; for a ``behaviour`` change (body only), ``retest``.

        ``qualified_name`` may instead be a place, ``file:line``: the declaration named on that line, or else the innermost one around it.
        """
        return await ctx.request_context.lifespan_context.get_impact(
            qualified_name,
            repository_id,
            snapshot_id=snapshot_id,
            max_depth=max_depth,
            evidence_types=evidence_types,
            limit=max_elements,
            offset=offset,
            exclude_roles=exclude_roles,
            change=change,
        )

    @server.tool()
    async def getBlastRadius(
        subject: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        max_depth: Annotated[int, Field(ge=1, le=30)] = 12,
        max_entries: Annotated[int, Field(ge=0, le=200)] = 25,
        exclude_tests: bool = False,
        max_groups: Annotated[int, Field(ge=1, le=200)] = 12,
        group: str | None = None,
        offset: Annotated[int, Field(ge=0)] = 0,
        view: Literal["units", "digest", "chains"] = "units",
        max_declarations: Annotated[int | None, Field(ge=1, le=2000)] = None,
    ) -> dict:
        """Everything a change can reach, transitively, up to the entry points that run it.

        ``subject`` is a qualified name, a place (``file:line``: the
        declaration there), a file path (all its declarations), a contract
        (``GET /api/x``, a gRPC method, a table) or a shared resource: a
        datastore (``redis``), a message destination (``chan:prebuilds``), a
        configuration key (``redis.address``) or a deployed service's
        qualified name. A short name several contracts share (the redis
        datastore and a ``redis`` key) walks from all of them; the answer
        names the others under ``also_matches``. A shared resource reaches every place that uses it,
        across files and services, in one call: prefer it to one call per
        file. A code subject's answer lists the shared resources it uses
        under ``shared_resources``, each with the subject to pass. Walks callers, interface
        dispatch, function values, pytest fixtures and FastAPI dependencies
        backwards, and across services through the routes, messages and
        tables that join them, breadth first, as deep as ``max_depth``.

        The default ``view="units"`` lists the reviewable units the change
        reaches outside tests, one line each, grouped by what the change does
        there (``consequences`` counts every unit per group: requests fail,
        startup fails, jobs or message handling fail, silent: work skipped,
        silent: messages dropped, silent: failure swallowed, degraded:
        fallback, UI shows errors, failure handled, callers fail): a class (its affected methods
        after the colon), an API handler, a consumer, a job, a UI component or
        a top-level function, with its file:line, kind, code hops, effect
        (propagates, catches, fallback), what it serves and the contracts its
        chain crosses. Units rank by path strength first: handlers,
        consumers, jobs and code that propagates or catches the failure;
        then UI code that propagates it over an API; then code that only sees
        a fallback; UI code that only catches or sees a fallback is rolled up
        into one ``rolled_up`` line per component (``offset`` lists it).
        Within each, like the digest. Tests are only counted.
        ``max_declarations`` units per page (100 by default; 200
        declarations for the digest), ``offset=next_offset`` pages on;
        ``totals`` says which page of how many, and on the last "complete".
        Every listed unit is affected: report each one under its group.

        ``view="digest"`` lists every affected declaration
        once, by component, one line each: where it is, its code hops from
        the change, whether it catches the failure, sees a fallback or
        propagates it, and its entry point role. Lines are ranked by where
        behaviour changes (direct users of the change or resource, failure
        catchers, the wrappers 2 to 3 hops out, then the rest, entry points
        last); ``totals`` says how many there are in how many components and
        how many this page shows; ``offset=next_offset`` pages on
        (``max_declarations`` per page). Every listed declaration is
        affected.

        ``view="chains"`` answers with counts (dependents by depth, files, entry points by
        role: api, consumer, interface, managed, main, ui, module, uncalled,
        test) and ``groups``: the entry points by role and the class, file or
        component holding them, each with its count, the class header
        (decorators, base types) and examples with the shortest chain to the
        change. ``max_entries`` examples in all, spread so every group listed
        gets one first; groups are picked one per role, then one per
        component and role, then by size. ``by_component`` counts dependents
        and entry points for every component reached. ``completeness`` says whether a limit cut the walk and
        which calls naming these declarations no rule linked. Pass
        ``group`` (an id from groups or by_component) to list that group's
        entry points, ``max_entries`` from ``offset``.
        """
        return await ctx.request_context.lifespan_context.get_blast_radius(
            subject,
            repository_id,
            snapshot_id=snapshot_id,
            max_depth=max_depth,
            max_entries=max_entries,
            exclude_tests=exclude_tests,
            max_groups=max_groups,
            group=group,
            offset=offset,
            view=view,
            max_declarations=max_declarations,
        )

    @server.tool()
    async def checkPlan(
        edits: list[dict],
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        title: str | None = None,
        max_sites: Annotated[int, Field(ge=1, le=500)] = 50,
    ) -> dict:
        """Check a proposed change plan before writing code: what it misses.

        ``edits`` is a list of typed edits, each ``{"op", "target"}`` with an
        optional ``id`` (default e1, e2, ...) and ``note``. ``op`` is
        ``change_signature``, ``remove``, ``rename``, ``move`` or
        ``replace`` (its users must change; ``replace`` also names its
        ``replacement``, and its users move to it), ``change_behaviour``
        (its users need re-testing), ``deprecate`` (its users are listed to
        move later) or ``add`` (recorded, not checked). ``target`` is a
        qualified name, a
        place (``file:line``), a file path or a contract (``GET /api/x``, a
        gRPC method, a table). The plan is checked against the snapshot and
        never stored in it.

        Answers in one call: ``scope_gap`` lists every place that must change
        with a breaking edit but that no edit of the plan changes (strongest
        evidence first), ``first_unplanned_break`` is its first entry,
        ``covered`` lists the places the plan already changes, and each edit
        has its ``must_change`` counts, its ``retest`` scope (dependents and
        entry points by role, transitively) and its ``completeness``. Add
        edits for the places in the gap and check again. ``verdict`` is
        ``gaps``, ``not_fully_checked``, ``no_known_gaps`` or
        ``invalid_plan``.
        """
        return await ctx.request_context.lifespan_context.check_plan(
            {"title": title, "edits": edits},
            repository_id,
            snapshot_id=snapshot_id,
            max_sites=max_sites,
        )

    @server.tool()
    async def openPlan(
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        title: str | None = None,
        edits: list[dict] | None = None,
    ) -> dict:
        """Start a plan you build one edit at a time, with an answer to each.

        Returns a ``session_id``. Add edits with addPlanEdit: each answer
        says at once what that edit forces, what it covers and what to do
        next, so plan step by step instead of checking a finished plan.
        Work top down when you can: first the contracts and services that
        change (a route, RPC, topic or table as target), then the files or
        components, then the declarations, closing each layer's gaps before
        the next. ``edits`` optionally starts the plan with edits (as for
        checkPlan).
        """
        try:
            return await ctx.request_context.lifespan_context.open_plan(
                repository_id, snapshot_id=snapshot_id, title=title, edits=edits
            )
        except ValueError as error:
            return {"status": "invalid_input", "error": str(error)[:500]}

    @server.tool()
    async def addPlanEdit(
        session_id: str,
        op: Literal[
            "change_signature",
            "remove",
            "rename",
            "move",
            "replace",
            "change_behaviour",
            "deprecate",
            "add",
        ],
        target: str,
        ctx: Context,
        replacement: str | None = None,
        id: str | None = None,
        note: str | None = None,
    ) -> dict:
        """Add one typed edit to an open plan and get its effect at once.

        ``op`` and ``target`` are as for checkPlan. The answer, in order:
        ``added`` (what the target resolved to, its layer, how many places
        it forces), ``coverage`` (forced places covered so far, and whether
        the graph saw every call naming the changed code), ``new_gaps``
        (places this edit forces that no edit covers, strongest evidence
        first) and ``first_unplanned_break``, ``now_covered`` (earlier
        gaps this edit closes), ``retest`` (direct users of a behaviour
        change), ``unknowns`` (calls naming it that no rule linked) and
        ``next``, the one step to take now.
        """
        edit = {"op": op, "target": target}
        if replacement:
            edit["replacement"] = replacement
        if id:
            edit["id"] = id
        if note:
            edit["note"] = note
        try:
            return await ctx.request_context.lifespan_context.add_plan_edit(
                session_id, edit
            )
        except ValueError as error:
            return {"status": "invalid_input", "error": str(error)[:500]}

    @server.tool()
    async def dropPlanEdit(session_id: str, edit_id: str, ctx: Context) -> dict:
        """Drop one edit from an open plan; the answer lists what reopens."""
        try:
            return await ctx.request_context.lifespan_context.drop_plan_edit(
                session_id, edit_id
            )
        except ValueError as error:
            return {"status": "invalid_input", "error": str(error)[:500]}

    @server.tool()
    async def getPlan(
        session_id: str,
        ctx: Context,
        max_elements: Annotated[int, Field(ge=1, le=500)] = 50,
    ) -> dict:
        """The whole plan an open session holds: its edits, coverage, gap
        and next step, and ``plan`` (the edits as checkPlan and
        checkPlanImplementation take them)."""
        try:
            return ctx.request_context.lifespan_context.plan_status(
                session_id, max_items=max_elements
            )
        except ValueError as error:
            return {"status": "invalid_input", "error": str(error)[:500]}

    @server.tool()
    async def reviewPlan(
        ctx: Context,
        session_id: str | None = None,
        edits: list[dict] | None = None,
        repository_id: str | None = None,
        snapshot_id: str | None = None,
        title: str | None = None,
        format: Literal["json", "markdown"] = "json",
        max_elements: Annotated[int, Field(ge=1, le=500)] = 50,
    ) -> dict:
        """Review a whole plan before it is carried out.

        Pass an open plan's ``session_id``, or ``edits`` with
        ``repository_id`` and ``snapshot_id``. The report: the verdict and
        summary of checkPlan, coverage per layer (contracts and services,
        components, declarations), the scope gap, blind spots, each edit's
        re-test scope, the plan by component with owners from CODEOWNERS
        (when a workspace is configured), and risks, each with the rule
        that found it (a breaking change across a contract with no expand
        step, gap places on weak evidence, blind spots, components with
        forced places but no edit). ``format`` "markdown" returns the same
        report as a design-doc section.
        """
        try:
            return await ctx.request_context.lifespan_context.review_plan(
                session_id=session_id,
                plan=None if edits is None else {"title": title, "edits": edits},
                repo_url=repository_id,
                snapshot_id=snapshot_id,
                format=format,
                max_items=max_elements,
            )
        except ValueError as error:
            return {"status": "invalid_input", "error": str(error)[:500]}

    @server.prompt(name="plan-a-change")
    def plan_a_change(change: str) -> str:
        """Plan a change layer by layer, with an answer to every edit."""
        return PLAN_A_CHANGE.format(change=change)

    @server.tool()
    async def checkPlanImplementation(
        edits: list[dict],
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        diff: str = "",
        title: str | None = None,
        max_elements: Annotated[int, Field(ge=1, le=500)] = 50,
    ) -> dict:
        """Check code written for a plan against that plan.

        ``edits`` is the plan, as for checkPlan. ``diff`` is the
        implementation as a unified diff against the snapshot's source
        (paths relative to the repository root, as `git diff` writes them).
        With no diff and a workspace configured, the implementation is the
        workspace's edits since its HEAD commit. Each changed line is
        mapped to the innermost declaration of the snapshot that holds it.

        ``planned_not_done`` lists edits whose target the diff leaves as it
        was; ``done_not_planned`` lists changed declarations and files no
        edit names (``in_plan_scope`` when checkPlan had listed the place as
        one that must change); ``users_left_unchanged`` lists the direct
        users of breaking edits that were carried out which the diff does
        not touch. With a workspace, the language checkers also run on the
        diff and their breaks are under ``compiler``. ``verdict`` is
        ``matches_plan``, ``diverges``, ``not_fully_checked`` (changed files
        the snapshot did not analyze, or a compiler check that did not cover
        every file) or ``invalid_plan``.
        """
        workspace = workspace_setting()
        try:
            return await ctx.request_context.lifespan_context.gate_plan(
                {"title": title, "edits": edits},
                diff,
                repository_id,
                snapshot_id=snapshot_id,
                workspace=workspace,
                git_dir=(
                    os.environ.get("DEEPTHOUGHT_WORKSPACE_GIT_DIR") or None
                    if workspace
                    else None
                ),
                max_items=max_elements,
            )
        except ValueError as error:
            return {"status": "invalid_input", "error": str(error)[:500]}

    @server.tool()
    async def searchContracts(
        query: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        kind: ContractKind = None,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """Find contracts by name, path or qualified name (empty lists all).

        Contracts are HTTP routes (``GET /api/x``), gRPC methods, GraphQL
        fields, message destinations and database tables; each comes with
        its provider and client counts. Pass one's ``qualified_name`` to
        getContractImpact.
        """
        return await ctx.request_context.lifespan_context.search_contracts(
            query,
            repository_id,
            snapshot_id=snapshot_id,
            kind=kind,
            limit=max_elements,
        )

    @server.tool()
    async def getContractImpact(
        qualified_name: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        max_depth: Annotated[int, Field(ge=1, le=5)] = 3,
        evidence_types: Evidence = None,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
        offset: Annotated[int, Field(ge=0, le=100_000)] = 0,
        exclude_roles: Roles = None,
    ) -> dict:
        """Get what a contract change affects: its providers and, transitively, its clients and their callers.

        ``providers`` lists the handlers, publishers, writers and mappings of
        the contract (searchContracts finds it). Dependents are the code that
        requests, consumes or reads it, then their callers, also across
        services, as for getImpact. Each dependent's ``action`` is
        ``must_change`` when it uses the contract directly or only through
        declarations whose parameter or result types carry the contract's
        messages (so it builds or reads them), ``retest`` when it reaches
        the contract through a wrapper that hides them, and ``unknown`` when
        the contract's message types are not known.
        """
        return await ctx.request_context.lifespan_context.get_contract_impact(
            qualified_name,
            repository_id,
            snapshot_id=snapshot_id,
            max_depth=max_depth,
            evidence_types=evidence_types,
            limit=max_elements,
            offset=offset,
            exclude_roles=exclude_roles,
        )

    @server.tool()
    async def getFileImpact(
        file_path: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        max_depth: Annotated[int, Field(ge=1, le=5)] = 3,
        evidence_types: Evidence = None,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
        offset: Annotated[int, Field(ge=0, le=100_000)] = 0,
        exclude_roles: Roles = None,
    ) -> dict:
        """Get files that depend on a file, transitively, over IMPORTS and DEPENDS_ON.

        A truncated list continues with ``offset`` set to its ``next_offset``.
        Each file's ``impact`` is ``direct`` at depth 1, else ``transitive``;
        ``exclude_roles`` leaves out tests, examples or generated files
        (``source_roles``).
        """
        return await ctx.request_context.lifespan_context.get_file_impact(
            file_path,
            repository_id,
            snapshot_id=snapshot_id,
            max_depth=max_depth,
            evidence_types=evidence_types,
            limit=max_elements,
            offset=offset,
            exclude_roles=exclude_roles,
        )

    @server.tool()
    async def getMembers(
        qualified_name: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """Get declarations directly nested in a declaration (CONTAINS), with evidence. ``qualified_name`` may instead be a place, ``file:line``: the declaration named on that line, or else the innermost one around it."""
        return await ctx.request_context.lifespan_context.get_members(
            qualified_name,
            repository_id,
            snapshot_id=snapshot_id,
            limit=max_elements,
        )

    @server.tool()
    async def getOwner(
        qualified_name: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """Get the declaration a declaration is directly nested in, with evidence. ``qualified_name`` may instead be a place, ``file:line``: the declaration named on that line, or else the innermost one around it."""
        return await ctx.request_context.lifespan_context.get_owner(
            qualified_name,
            repository_id,
            snapshot_id=snapshot_id,
            limit=max_elements,
        )

    @server.tool()
    async def getBaseTypes(
        qualified_name: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        evidence_types: Evidence = None,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """Get the bases a class or interface names (INHERITS_FROM), with evidence. ``qualified_name`` may instead be a place, ``file:line``: the declaration named on that line, or else the innermost one around it."""
        return await ctx.request_context.lifespan_context.get_base_types(
            qualified_name,
            repository_id,
            snapshot_id=snapshot_id,
            evidence_types=evidence_types,
            limit=max_elements,
        )

    @server.tool()
    async def getSubtypes(
        qualified_name: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        evidence_types: Evidence = None,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """Get classes and interfaces naming this one as a base, with evidence. ``qualified_name`` may instead be a place, ``file:line``: the declaration named on that line, or else the innermost one around it."""
        return await ctx.request_context.lifespan_context.get_subtypes(
            qualified_name,
            repository_id,
            snapshot_id=snapshot_id,
            evidence_types=evidence_types,
            limit=max_elements,
        )

    @server.tool()
    async def getFileImports(
        file_path: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        evidence_types: Evidence = None,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """Get files this file's imports were linked to, with evidence and rule."""
        return await ctx.request_context.lifespan_context.get_file_imports(
            file_path,
            repository_id,
            snapshot_id=snapshot_id,
            evidence_types=evidence_types,
            limit=max_elements,
        )

    @server.tool()
    async def getFileImporters(
        file_path: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        evidence_types: Evidence = None,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """Get files whose imports were linked to this file, with evidence and rule."""
        return await ctx.request_context.lifespan_context.get_file_importers(
            file_path,
            repository_id,
            snapshot_id=snapshot_id,
            evidence_types=evidence_types,
            limit=max_elements,
        )

    @server.tool()
    async def listComponents(
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        kind: str | None = None,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """List components build manifests declare (Python projects, npm packages, Go modules, Cargo packages, Maven modules, Compose services) with file counts."""
        return await ctx.request_context.lifespan_context.list_components(
            repository_id, snapshot_id=snapshot_id, kind=kind, limit=max_elements
        )

    @server.tool()
    async def getFileComponents(
        file_path: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """Get the nearest enclosing component of each kind for a file, with evidence and rule."""
        return await ctx.request_context.lifespan_context.get_file_components(
            file_path, repository_id, snapshot_id=snapshot_id, limit=max_elements
        )

    @server.tool()
    async def getComponentDependencies(
        qualified_name: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        incoming: bool = False,
        evidence_types: Evidence = None,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """Get components a component's manifest requires (or, incoming, that require it), with the declaration, evidence and rule."""
        return await ctx.request_context.lifespan_context.get_component_dependencies(
            qualified_name,
            repository_id,
            snapshot_id=snapshot_id,
            incoming=incoming,
            evidence_types=evidence_types,
            limit=max_elements,
        )

    @server.tool()
    async def getComponentImpact(
        qualified_name: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        max_depth: Annotated[int, Field(ge=1, le=5)] = 3,
        evidence_types: Evidence = None,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
        offset: Annotated[int, Field(ge=0, le=100_000)] = 0,
    ) -> dict:
        """Get components that transitively require, deploy or select a component, each with its path and weakest evidence.

        A truncated list continues with ``offset`` set to its ``next_offset``.
        """
        return await ctx.request_context.lifespan_context.get_component_impact(
            qualified_name,
            repository_id,
            snapshot_id=snapshot_id,
            max_depth=max_depth,
            evidence_types=evidence_types,
            limit=max_elements,
            offset=offset,
        )

    @server.tool()
    async def getComponentFiles(
        qualified_name: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        after_path: str = "",
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """Page through the files of a component, by path."""
        return await ctx.request_context.lifespan_context.get_component_files(
            qualified_name,
            repository_id,
            snapshot_id=snapshot_id,
            after_path=after_path,
            limit=max_elements,
        )

    @server.tool()
    async def getCallSites(
        name: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        file_path: str | None = None,
        target: str | None = None,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """List the call sites of a name (the callee's last name, `param` for `c.req.param()`) and count them: linked ones with their target and rule, unresolved and ambiguous ones with the reason no rule linked them. Each call site names its caller (the function, method or file around it, with its line span and signature) and whether that file is a test or an example. `target` (a qualified name, or `file:line` of the declaration) keeps only calls of that one declaration, leaving out same-named members of other types."""
        return await ctx.request_context.lifespan_context.get_call_sites(
            name,
            repository_id,
            snapshot_id=snapshot_id,
            file_path=file_path,
            target=target,
            limit=max_elements,
        )

    @server.tool()
    async def getSharedTables(
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """List database tables that code in more than one package declares, maps, reads or writes, with each package's roles (shared-database coupling)."""
        return await ctx.request_context.lifespan_context.get_shared_tables(
            repository_id,
            snapshot_id=snapshot_id,
            limit=max_elements,
        )

    @server.tool()
    async def findReferences(
        native_symbol: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        file_path: str | None = None,
        after_reference_id: str = "",
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """List SCIP occurrences of a native symbol and the definitions they name.

        Get native_symbol from searchCodeElements. Local symbols need file_path.
        Continue a truncated list with the last reference_id.
        """
        return await ctx.request_context.lifespan_context.get_references(
            native_symbol,
            repository_id,
            snapshot_id=snapshot_id,
            file_path=file_path,
            after_reference_id=after_reference_id,
            limit=max_elements,
        )

    @server.tool()
    async def findImplementations(
        native_symbol: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        file_path: str | None = None,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """Find symbols implementing, extending or overriding a SCIP symbol."""
        return await ctx.request_context.lifespan_context.get_implementations(
            native_symbol,
            repository_id,
            snapshot_id=snapshot_id,
            file_path=file_path,
            limit=max_elements,
        )

    @server.tool()
    async def getSupertypes(
        native_symbol: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        file_path: str | None = None,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """Get the symbols a SCIP symbol implements, extends or overrides."""
        return await ctx.request_context.lifespan_context.get_supertypes(
            native_symbol,
            repository_id,
            snapshot_id=snapshot_id,
            file_path=file_path,
            limit=max_elements,
        )

    @server.tool()
    async def getFileDependencies(
        file_path: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """Get files declaring symbols this file references (SCIP, resolved)."""
        return await ctx.request_context.lifespan_context.get_file_dependencies(
            file_path, repository_id, snapshot_id=snapshot_id, limit=max_elements
        )

    @server.tool()
    async def getFileDependents(
        file_path: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
        max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict:
        """Get files that reference symbols declared in this file (SCIP, resolved)."""
        return await ctx.request_context.lifespan_context.get_file_dependents(
            file_path, repository_id, snapshot_id=snapshot_id, limit=max_elements
        )

    @server.tool()
    async def explainEdge(
        edge_id: str,
        repository_id: str,
        snapshot_id: str,
        ctx: Context,
    ) -> dict:
        """Explain one stored edge: endpoints, location, evidence type and rule."""
        return await ctx.request_context.lifespan_context.explain_edge(
            edge_id,
            repository_id,
            snapshot_id=snapshot_id,
        )

    workspace = workspace_setting()
    if workspace:
        # The compiler check of an edit runs on the working copy the graph
        # answers are checked against, on scratch copies of it.
        git_dir = os.environ.get("DEEPTHOUGHT_WORKSPACE_GIT_DIR") or None

        check_format = os.environ.get("DEEPTHOUGHT_QUERY_FORMAT", "json")
        if check_format not in ("json", "text"):
            raise ValueError("DEEPTHOUGHT_QUERY_FORMAT must be json or text")

        @server.tool()
        async def checkEdit(
            ctx: Context,
            diff: str = "",
            max_elements: Annotated[int, Field(ge=1, le=500)] = 100,
            format: Literal["json", "text"] | None = None,
        ):  # No return annotation: the report is a dict or its text.
            """Type-check edits and list what they break elsewhere.

            With no diff, checks the edits already made to the working copy
            (every change since its git HEAD commit, new files included).
            With a unified diff (paths relative to the repository root, as
            `git diff` writes them), checks that proposed edit on top of the
            working copy as it is now. Each edited language's own checker
            runs before and after (Go: go/types over every package and test;
            TypeScript: tsc; Python: pyright). breaks are diagnostics only the
            edited code has, at their line in the unedited source, with the
            declaration that holds them: callers, importers and tests the edit
            broke. edit_diagnostics are errors on lines the edit wrote.
            complete is false when a check could not run or files were not
            checked (unchecked_files). verdict is breaks, no_breaks (every
            edited file was checked) or not_fully_checked, and summary says
            it in one sentence, naming each edited file no checker read and
            why. files says, per edited file, whether it was checked and
            which imports could not be resolved. environment lists new
            diagnostics caused by what the checker could not find (packages
            or type definitions not installed), not by the edit. Missing
            node_modules are installed into a cache and the workspace's own
            packages linked by name before checking. At most max_elements
            breaks are returned; total_breaks counts all.

            same_calls lists, for each function the edit changes a call to,
            the calls of it the edit leaves as they were (callers, files,
            lines, and whether a line reads the same as a changed one): the
            other places the same change may be needed.

            tests are the existing tests the graph links to the declarations
            the edit changes (changed): each test that calls one, directly or
            up to four calls away (through interface methods, functions
            passed as values and pytest fixtures too), nearest first, with
            run, the commands that run them (go test -run, pytest node ids;
            test files for JavaScript and TypeScript). The type check says
            whether the edit compiles; these tests say whether the code they
            exercise still behaves. Tests the edit adds are not in the graph.

            format "text" writes the report as short lines, verdict first.
            """
            from .edit_check import check_edit, check_working_copy

            try:
                if diff.strip():
                    report = await asyncio.to_thread(check_edit, workspace, diff)
                else:
                    report = await asyncio.to_thread(
                        check_working_copy, workspace, git_dir=git_dir
                    )
            except ValueError as error:
                failure = {"status": "invalid_diff", "error": str(error)[:500]}
                if (format or check_format) == "text":
                    return "The edit was not checked: " + failure["error"]
                return failure
            breaks = report["breaks"]
            report["total_breaks"] = len(breaks)
            report["truncated"] = len(breaks) > max_elements
            report["breaks"] = breaks[:max_elements]
            report["status"] = "succeeded"
            try:
                service = ctx.request_context.lifespan_context
            except (AttributeError, LookupError, ValueError):
                service = None  # no graph behind this server
            if service is not None and hasattr(service, "tests_reaching"):
                try:
                    report["tests"] = await service.tests_reaching(
                        report.get("changed_lines")
                    )
                except Exception as error:  # the type check still stands
                    report["tests"] = {
                        "status": "failed",
                        "error": str(error)[:300],
                        "tests": [],
                    }
            if service is not None and hasattr(service, "sibling_calls"):
                from .graph_queries import sibling_sentences

                try:
                    report["same_calls"] = await service.sibling_calls(
                        report.get("changed_lines"), report.get("changed_text")
                    )
                    report["sibling_lines"] = sibling_sentences(report["same_calls"])
                except Exception as error:  # the type check still stands
                    report["same_calls"] = {
                        "status": "failed",
                        "error": str(error)[:300],
                        "calls": [],
                    }
            # Line texts were for matching calls, not for the reader.
            report.pop("changed_text", None)
            if (format or check_format) == "text":
                from .edit_check import report_text

                return report_text(report)
            report.pop("sibling_lines", None)
            return report

    if os.environ.get("DEEPTHOUGHT_ALLOW_DATABASE_SCOPE_CYPHER") == "1":
        # Results come back as JSON rows unless the server is started with
        # DEEPTHOUGHT_QUERY_FORMAT=text; a call can still ask for either.
        default_format = os.environ.get("DEEPTHOUGHT_QUERY_FORMAT", "json")
        if default_format not in ("json", "text"):
            raise ValueError("DEEPTHOUGHT_QUERY_FORMAT must be json or text")

        from .query_guide import GUIDE

        @server.tool(description=GUIDE)
        async def queryGraph(
            query: str,
            parameters: dict,
            repository_id: str,
            snapshot_id: str,
            ctx: Context,
            max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
            format: Literal["json", "text"] | None = None,
        ):  # No return annotation: FastMCP would wrap a dict-or-text union;
            # JSON rows are returned with their structured content below.
            """Run bounded read-only Cypher in an explicitly dedicated snapshot database.

            The tool's description is ``query_guide.GUIDE``: when to ask the
            graph instead of the shell, and worked queries. format "text"
            writes the rows as short sentences with a closing coverage line;
            "json" returns status, items, returned and truncated.
            """
            service = ctx.request_context.lifespan_context
            if (format or default_format) == "text":
                return await service.query_cypher_text(
                    query,
                    parameters,
                    repository_id,
                    snapshot_id=snapshot_id,
                    allow_database_scope=True,
                    limit=max_elements,
                )
            rows = await service.query_cypher(
                query,
                parameters,
                repository_id,
                snapshot_id=snapshot_id,
                allow_database_scope=True,
                limit=max_elements,
            )
            # Rows keep their structured content, as with an annotated tool.
            return CallToolResult(
                content=[
                    TextContent(
                        type="text",
                        text=pydantic_core.to_json(
                            rows, fallback=str, indent=2
                        ).decode(),
                    )
                ],
                structuredContent=rows,
            )

    return server


def main():
    try:
        instructions = asyncio.run(startup_instructions())
    except Exception as error:  # The tools still work; say why there is no map.
        import sys

        print(f"DeepThought: no graph map at startup: {error}", file=sys.stderr)
        instructions = None
    create_server(instructions).run(transport="stdio")


if __name__ == "__main__":
    main()
