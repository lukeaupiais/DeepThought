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
from collections import OrderedDict
from contextlib import asynccontextmanager
import os
from typing import Annotated, Literal

from . import reply_limit
from .graph_cli import connection_settings, query_observer, workspace_setting

# Sent when the graph could not be read at startup.
_MORE_HOW = 'checkPlan(plan="{plan}", more=true) lists the lines that follow'

FALLBACK_INSTRUCTIONS = (
    "DeepThought answers questions from a code graph. Call listSnapshots and "
    "describeSnapshot to see what it holds. For what a change can reach, call "
    "getBlastRadius first."
)


# Planning in rounds, as an MCP prompt.
PLAN_IN_ROUNDS = (
    "Plan this change without editing any code: {change}\n\n"
    "Nobody lists every place a change needs in one go. Plan in rounds:\n"
    "1. Open the plan with editPlan(intent=..., repository_id=..., "
    "snapshot_id=...) on the latest complete snapshot.\n"
    "2. Add the first step at the level the change is thought about: a "
    "service, contract, package or declaration (editPlan op and target). "
    "Say what the code should become: add new code (with the links it "
    "makes), remove, modify, link or unlink.\n"
    "3. Read what the graph settled and what it asks: added names the "
    "follow-on edits the graph put in the plan itself (places a step "
    "provably breaks, each with the link that proves it, and the renames, "
    "moves and signature changes the language's refactoring tool already "
    "wrote with their call sites), and answer_now "
    "asks at most eight questions, those keeping the plan from green "
    "first (first), then the strongest of the rest (also). Every other "
    "open place is counted (look_here) and listed in the answer to look "
    "at, not asked. A place inside the "
    "code a step targets is part of that step; held lists the declarations "
    "a step names and those in its target that use them, with the library "
    "names each uses. "
    "A place that uses what changes shows that line of code (L<line>: "
    "code) and what its body does with the calls it makes (does: the "
    "checks it makes before going on, what it branches on, what it "
    "returns): decide from these, and open the file only to inspect a body "
    "they do not settle. The graph is the way to find places; the shell "
    "is for reading code at that lowest level. "
    "Refine the plan by its steps: add the preparations, consumers and "
    "contracts the impact calls for. A must-change place needs a step; if "
    "it really stays as it is, narrow the step that forces it. What a "
    "change does not affect is the graph's to say: places leave the plan "
    "only when its steps no longer reach them. When removing a step takes "
    "places out of the "
    "plan, the answer lists them: check they really stay as they are.\n"
    "4. Repeat: each new step reaches further. checkPlan shows what is new "
    "since the last check. Stop when every area has a step or a note and "
    "you judge the wider impact covered.\n"
    "{report}"
)
# Step 5: the engine writes the answer from the plan.
REPORT_BY_ENGINE = (
    '5. Call checkPlan(report=true, parts=["final_answer"]): final_answer '
    "is the plan's answer, written from the plan (other reports name it "
    "without its text). Give it as your final answer as it is. If a "
    "line is wrong or a change is missing, change the plan (a step, or a "
    "decision with its reason) and ask for the report again; do not "
    "rewrite the text."
)


_STEP_FIELDS = (
    "op",
    "target",
    "aspect",
    "name",
    "to",
    "links",
    "kind",
    "parts",
    "note",
    "reach",
    "signature",
    "signatures",
    "callers",
    "arguments",
    "reason",
    "uses",
    "exactly",
    "without",
    "replaces",
)


def _kept(k, v):
    # ``uses`` [] is an answer (nothing new), not a missing field.
    return bool(v) or (k == "uses" and isinstance(v, list))


def plan_steps(op, target, targets, steps, **fields):
    """The steps one editPlan call adds: ``op`` on each of ``target`` and
    ``targets`` with the call's own fields, then each of ``steps``, a dict
    of the same fields (its ``op`` defaulting to the call's). None when the
    call adds no step."""
    out = []
    if op:
        for one in [t for t in list(target) + list(targets or []) if t] or [None]:
            change = {"op": op, "target": one, **fields}
            out.append({k: v for k, v in change.items() if _kept(k, v)})
    elif target or targets or any(fields.get(k) for k in ("name", "to", "links")):
        raise ValueError("a step needs op")
    for one in steps or ():
        one = dict(one)
        if "replacement" in one and not one.get("to"):
            one["to"] = one.pop("replacement")
        change = {k: one.get(k) for k in _STEP_FIELDS}
        change["op"] = change["op"] or op
        if not change["op"]:
            raise ValueError(f"a step needs op: {one!r}")
        out.append({k: v for k, v in change.items() if _kept(k, v)})
    return out or None


async def startup_instructions(timeout=30):
    """The map of what the database's graph holds (``graph_map``), which the
    server sends to the client as its instructions before the first call."""
    from ..query.graph_map import graph_map
    from ..query.service import GraphQueryService
    from ..storage.graph.connection import Neo4jConnectionManager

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
    from ..query.service import GraphQueryService
    from ..storage.graph.connection import Neo4jConnectionManager

    # The lifespan below runs once per client connection, so a plan kept on
    # the service would vanish when a client reconnects mid-plan. Plans live
    # as long as the server process instead.
    plan_sessions = OrderedDict()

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
        service._plan_sessions = plan_sessions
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
        changes: (
            list[
                Literal[
                    "nodes.added",
                    "nodes.removed",
                    "nodes.changed",
                    "edges.added",
                    "edges.removed",
                ]
            ]
            | None
        ) = None,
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
            "JsonRpcMethod",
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
        exclude_tests: bool = False,
        group: str | None = None,
        failure: bool | None = None,
        guard: str | list[str] | None = None,
    ) -> dict:
        """Every place a change or a failure reaches, across files and services.

        ``subject`` is what changes or fails: a qualified name, a place
        (``file:line``), a file path, a contract (``GET /api/x``, a gRPC
        method, a table) or a shared resource: a datastore (``redis``), a
        message destination (``orders:created``), a configuration key
        (``redis.address``) or a deployed service by name (``api``). A shared
        resource reaches every place that uses it in one call: prefer it to
        one call per file. Walks callers, interface dispatch, function
        values, and the routes, messages, tables and settings that join
        services, as deep as they go.

        Answers like grep: ``says`` in one sentence, then ``paste``: every
        place, one line per file (``file: Name (line), ...``) under a header
        that counts them; put every line in your answer. ``by_component``
        then says what happens at the first places of each component
        (``file:line Name: how the change reaches it, what happens there``:
        ``calls DataCache.get, falls back to the database``); ``group`` (a
        component, ``tests`` or ``mocks``) describes all of one. A
        datastore or a deployed service is walked as a failure (``failure``
        overrides): where a caller handles the error and carries on, the walk
        stops, and what lies behind is counted under
        ``behind_handled_errors``; code that reads what the failed side
        writes or sends works on stale or missing data, and says which.
        ``completeness`` says whether the list is everything.
        ``text_search`` accounts for every line of the analyzed files that
        names the subject (a declaration, a variable or a message
        destination): uses by the places listed, imports, comments, other
        declarations of the name, calls no resolver linked and why, and the
        lines nothing accounts for, by file:line. When nothing is left,
        ``completeness`` says a text search for the name finds nothing more:
        do not grep for it. One call answers the question: calling again with
        the same subject returns the same answer.

        ``guard`` (an access, tenancy or feature check, named as a subject
        is, or a list of them) lists only what reaches the subject without
        passing through any of them: code that calls the guard, or a wrapper that calls it,
        is not walked past. With the subject the protected data (a table,
        a model, a store method), it answers "what reads this without the
        check": jobs, notifications, search, commands and handlers that
        skip it. Its ``goes_out`` says where the data goes once read,
        checked or not: one line per declaration that hands it out of the
        code (a reply, a request, a message, another table, a library),
        those without the check first; a reply after the check goes to the
        caller it asked about and is only counted. ``same_data`` names the
        tables the subject checks (its model's, what it reads itself) and
        those most of its callers go on to read, each with that call ready
        to make.
        """
        return await ctx.request_context.lifespan_context.get_blast_radius(
            subject,
            repository_id,
            snapshot_id=snapshot_id,
            exclude_tests=exclude_tests,
            group=group,
            failure=failure,
            guard=guard,
        )

    _held = reply_limit.Held()

    def _fit(reply, plan, current=None):
        key = (reply.get("plan") if isinstance(reply, dict) else None) or plan
        return _held.fit(reply, key, _MORE_HOW.format(plan=key), current=current)

    @server.prompt(name="plan-a-change")
    def plan_a_change(change: str) -> str:
        """Plan a change in rounds: intent, impact, preparations, decisions."""
        return PLAN_IN_ROUNDS.format(change=change, report=REPORT_BY_ENGINE)

    @server.tool()
    async def editPlan(
        ctx: Context,
        plan: str | None = None,
        intent: str | None = None,
        repository_id: str | None = None,
        snapshot_id: str | None = None,
        op: (
            Literal[
                "add",
                "remove",
                "modify",
                "link",
                "unlink",
                "replace",
                "rename",
                "move",
                "change_signature",
                "change_behaviour",
                "deprecate",
            ]
            | None
        ) = None,
        target: str | None = None,
        targets: list[str] | None = None,
        aspect: Literal["name", "location", "signature", "behaviour"] | None = None,
        name: str | None = None,
        to: str | None = None,
        links: list[str] | None = None,
        kind: str | None = None,
        replacement: str | None = None,
        parts: list[str] | None = None,
        note: str | None = None,
        reach: int | None = None,
        signature: str | None = None,
        signatures: dict[str, str] | None = None,
        callers: str | dict[str, str] | None = None,
        arguments: dict[str, str | dict[str, str]] | None = None,
        uses: list[str] | None = None,
        exactly: list[str | dict] | None = None,
        without: str | None = None,
        remove_step: str | list[str] | None = None,
        decide: list[str | dict] | None = None,
        steps: list[dict] | None = None,
        verdict: Literal["change", "covered", "not_same"] | None = None,
        reason: str | None = None,
        covered_by: str | None = None,
        checked_by: str | None = None,
        revert: str | None = None,
        document: dict | None = None,
    ) -> dict:
        """Make one recorded change to a plan kept in the graph.

        A change to an open plan answers at once: one still being read
        says so (``reading``) and is recorded in the background, in the
        order sent; ``checkPlan`` waits for it and answers with what it
        added, and what it said comes with the next answer (``landed``).
        A ``checkPlan`` whose time runs out first gives its last answer to
        work on meanwhile, saying how many changes are still recorded.

        A plan is refined in rounds, never settled in one answer. Open it
        with ``intent`` (the change, in your words, at any size),
        ``repository_id`` and ``snapshot_id``; the answer gives ``plan``.
        Give ``target`` (or ``targets``) with the intent and no ``op``,
        and the graph drafts the first steps: a behaviour step on each,
        with its current header. Change the design on top of the draft;
        a drafted step is reworded (``replaces``) on the same code or
        code inside or around it, never removed or withdrawn. Every
        step also reaches the code on the same seam as what it changes:
        other code writing the same data, the interface member it
        implements and its other implementations, and the code serving
        the same contract or the contract it calls. Something shared by
        more than ten others is a hub, not a seam, and reaches nothing.
        Then, per call:

        - a step: what the code should become, as general moves on any
          node the graph holds (a declaration, file, component, route,
          RPC, topic, table, configuration key) or any link between two:
          ``op`` add (new code: ``name``, and ``target`` for where it
          goes), remove, modify (``aspect`` name, location, signature or
          behaviour; ``to`` for the new name or location; ``parts`` for
          the members, fields or columns that change, or a file's
          declarations and the RPCs or routes it declares: a step that
          changes a file's code names the parts that change: one naming
          none is refused with the file's declarations listed), link or unlink
          (from ``target`` to ``to``, ``kind`` the link's type such as
          CALLS, IMPLEMENTS, READS, WRITES, PUBLISHES, REQUESTS), or
          replace (``to`` replaces ``target``). rename, move,
          change_signature, change_behaviour and deprecate are
          shorthands for modify. Say what changes shape: when a name,
          signature, field, location or the code itself goes, use
          rename, change_signature, move, remove or replace (with
          ``parts`` for the members that change). Every place such a
          step provably breaks becomes a suggested edit, in the plan
          unless you reject it with a reason, as a refactoring tool
          updates every reference. change_behaviour keeps the shape:
          its users are only re-tested and counted, not asked about. A
          change_behaviour or modify step on code others use through its
          signature gives the header it ends with: ``signature`` for one
          declaration, ``signatures`` ({name: header}) for the parts it
          names; give the current header when it stays. The engine
          compares them with the graph's: a changed header (parameters,
          result or name) makes the step a signature change and its
          users suggested edits; an unchanged header, or one that only
          adds parameters callers may leave out, keeps it a behaviour
          change. Such a step also gives ``uses``: the code its new
          behaviour uses that it does not use today (names, or names the
          plan adds; [] when nothing new). Without the headers and
          ``uses`` the step is refused, with the current headers listed.
          A step whose code takes a new input (a parameter callers may
          leave out, or a member added to a record its code takes) gives
          ``without``: what its code does when a caller passes no such
          input (for example "drops the filter", "uses the default
          zone"). Every question about a caller that passes none shows
          it, and the plan is not green until each such step says it.
          An add step gives ``uses`` too: the existing code, data or
          contracts the new code will use ([] when none). The code that
          already uses them is reached, as peers of the step: each is
          changed, reused, or ruled out with a reason.
          A header change that breaks users says how it treats them:
          ``callers`` change (all of them change; with a ``reason`` when
          they span more than one file), optional or default (a header
          whose new parameters callers may leave out: none change), or
          beside (the new header under a new name is added beside the
          old one, which stays); {name: choice} per part. Without it the
          step is refused with the break counted. ``arguments`` says
          what existing calls pass for each new parameter: {parameter:
          value} for every call, or {parameter: {caller: value, "*":
          value for the other callers}}; once the plan is green, the
          language's refactoring tool writes them into the calls. A declaration whose
          shape stays but that does not reach what it now ``uses`` (an
          instance of the type holding it: not its owner, not in its
          signature, not a field it or its parameters hold, not used
          there today) gets a suggested shape change: its owner's
          constructor takes it, else its users hand it over. A
          behaviour step on code other files use reaches every user of
          it in other files, the clients of contracts it serves and the
          readers of data it writes: the graph, not the step, says who
          may see a difference. ``exactly`` [{"kind", "part", "why",
          "of"}] adds places further away: range (what it returns or
          answers covers more or less), failure (how it fails, what it
          refuses or a check it makes changes), effects (what it writes,
          sends or deletes changes; needs ``data``, the fields, columns,
          tables or keys whose writing changes, so readers of the rest stay
          out), order (when it runs, or what runs
          before it, changes), input (it needs more from what it is
          given: callers through pass-through callers), every (the
          change applies to every user of one shared declaration:
          ``of``), or shape (give the header instead). ``answer`` on
          range names the one member of the answer that changes, and
          ``data`` on failure, effects or order the data whose writing
          changes: users reading only other members or other data are
          then proven unaffected and left out. Shape and
          failure places are exact (each reads the changed part or
          handles the failure, or not); the others come grouped by how
          they use the changed thing. A step on a data
          record other files use gives the record's members. Each place
          reached this way is listed by group, to check; decide
          change where code there changes. A step that changes a check (code
          whose callers act on its answer) lists, past the check's
          direct users, the callers that hand it what it decides on,
          nearest levels first; ``reach`` (a number of caller levels)
          widens or narrows how many levels it lists. ``part`` on
          failure names the parameter the check decides on: the graph
          then traces each value reaching it back to where it starts.
          Callers that build that value themselves are proven safe;
          each outside input (a route, consumer, command or function
          handed on as a value) that reaches the check comes as one
          line with its path, those that skip the plan's other checks
          first. ``links`` lists the links new or changed
          code makes ("CALLS Store.save", "IMPLEMENTS Reader"), to code or
          to names the plan adds. ``targets`` applies one move to
          several targets; ``steps`` adds several steps in one call,
          each a dict of these fields (``op``, ``target``, ``parts``,
          ``note`` ...). Start at the level the change is thought
          about, then add the preparations and consumer work the impact
          calls for.
        - a decision: ``decide`` (places as ``file:line``, whole files,
          impact group ids, areas or component names), ``verdict`` change (needs its own
          work), covered (a step handles it; ``covered_by`` names the
          step), or not_same with a reason, only for a place listed as
          "same change here?" (code elsewhere doing the same work, which
          no link from the change reaches) or in will_use (code already
          using a piece new code will use). There is no not_affected
          verdict: other places leave the plan only when its steps no
          longer reach them. A place where outside input reached a
          check a step removes or changes (unchecked_inputs,
          skips_check) closes as not_same only with ``checked_by``:
          the qualified name of another check the graph shows on its
          path (called there, or applied as decorator or middleware).
          Several decisions go
          in one call as ``{"places": [...], "reason": ...}`` items
          (``verdict``, ``covered_by`` and ``checked_by`` too, else
          the call's);
          ``{"place", "reason"}`` gives one place a reason of its own.
        - a decision document: ``document`` with ``title``,
          ``rationale``, ``context``, ``constraints`` and ``acceptance``
          (lists), ``about`` (the code it concerns, named as for
          ``target``), ``steps`` (the step ids it motivates) and
          ``status`` (proposed, accepted, superseded, rejected). Pass
          its ``id`` to revise one: only the fields given change. A
          document goes stale when code it is about changes or goes.
        - ``remove_step`` (a step id, or a list of them to remove at
          once) or ``revert`` (a commit id). To reword a step, add the
          new wording with ``replaces`` (the ids it replaces) instead
          of removing and adding again. The graph alone says what a
          change reaches; places that use a changed result are always
          listed to check.

        Every change is a commit: nothing is overwritten, and the code
        graph is never edited; proposed code is kept beside it. The
        answer says what changed, ``added`` (the follow-on edits the
        graph put in the plan itself: places a step provably breaks,
        each with the step it follows from and the link that proves
        it; and, once the language's refactoring tool has written a
        rename, move or signature step with its call sites, one line
        saying so), ``answer_now`` (at most eight questions: ``first`` keep the
        plan from green, ``also`` are the strongest of the rest;
        ``look_here`` counts the other open places, listed in the answer
        and not asked), ``forgot`` (answers that went with a removed or
        replaced step), ``held`` (the declarations each new step holds, a file's or a
        class's, with the outside packages and library names each uses:
        the step's own code; say in the plan which of them change),
        ``dropped_from_plan`` (when a removed or
        reverted step takes places out of the plan), ``proposed_code``, ``overlay_conflicts``
        (a new link to code the plan removes, a link to remove that the
        code does not have, a name already taken), ``open_count``,
        ``contradicted`` (decisions the graph disagrees with) and
        ``next``.
        """
        draft = None
        if intent and not plan and not op and not steps and (target or targets):
            # Opening with the code the change is about: the graph drafts
            # the plan's first steps from it.
            draft = [t for t in [target, *(targets or [])] if t]
            target, targets = None, None
        try:
            step = plan_steps(
                op,
                [target] if target else [],
                targets,
                steps,
                aspect=aspect,
                name=name,
                to=to or replacement,
                links=links,
                kind=kind,
                parts=parts,
                note=note,
                reach=reach,
                signature=signature,
                signatures=signatures,
                callers=callers,
                arguments=arguments,
                uses=uses,
                exactly=exactly,
                without=without,
                reason=reason if op else None,
            )
        except ValueError as error:
            return {"status": "invalid_input", "error": str(error)[:500]}
        from ..planning import loop as plan_loop

        try:
            if intent and not plan and not repository_id:
                # One repository in the database: open the plan on it.
                (
                    repository_id,
                    newest,
                ) = await ctx.request_context.lifespan_context.sole_snapshot()
                snapshot_id = snapshot_id or newest
            reply = await plan_loop.edit_plan_soon(
                ctx.request_context.lifespan_context,
                plan=plan,
                repo_url=repository_id,
                snapshot_id=snapshot_id,
                intent=intent,
                steps=step,
                remove_step=remove_step,
                decide=decide,
                verdict=verdict,
                reason=reason,
                covered_by=covered_by,
                checked_by=checked_by,
                revert=revert,
                document=document,
                draft=draft,
            )
        except ValueError as error:
            return {"status": "invalid_input", "error": str(error)[:500]}
        return _fit(reply, plan)

    @server.tool()
    async def checkPlan(
        plan: str,
        ctx: Context,
        snapshot_id: str | None = None,
        report: bool = False,
        diff: str = "",
        full: bool = False,
        parts: list[str] | None = None,
        answer: str = "",
        more: bool = False,
    ) -> dict:
        """What changed in a plan since the last check: the next
        questions (``answer_now``: at most eight, those keeping the plan
        from green first), decisions newly contradicted by the graph or
        stale (no longer reached), and one line of counts. Earlier checks are not
        repeated. ``report=true`` lists the whole plan once, for the
        final report: every step, everything open, ``plan_places``
        (every place the plan changes, one line per file, to report as
        is), ``changes`` (the same places grouped by reason, each reason
        once with the files and names it changes:
        ``{why: ["path: A, B", ...]}``). A report gives every short
        part whole, and names the long parts
        (``changes``, ``steps``, ``open``, ``open_groups`` (the open
        re-test places by impact group, every group, to decide by id),
        ``open_tests_and_generated``, ``overlay``, ``documents``,
        ``plan_places``) with their line counts
        in ``more_parts``: ``parts=["open", ...]`` lists those,
        ``full=true`` every part. Every report names
        ``final_answer`` (the answer written from the plan, to hand in
        as it is; ``parts=["final_answer"]`` gives it whole) and
        ``plan_places`` in ``more_parts``:
        a wrong or missing line is fixed in the plan, not the text. A
        part an earlier report gave and that has not
        changed since is named in ``same_as_last_report`` instead of
        repeated, with ``full=true`` too; a part asked for again gives
        only its lines new since it was last given, with how many are
        gone. A
        newer
        ``snapshot_id`` re-reads the plan on that snapshot
        first. ``stale_documents`` lists decision documents whose code
        changed or went since they were written. ``diff`` (a unified
        diff of proposed .proto or OpenAPI files, against the snapshot's
        source) is checked with buf breaking and oasdiff breaking:
        ``contract_breaks`` lists each break with the RPC, field or
        operation it is about and the step that covers it, if any. The
        plan is
        kept in the graph as a layer of proposed code beside the
        snapshot: a ``Layer`` (``layer_id`` = the plan id) with changed
        copies of the code it changes and ``Decision`` nodes ``ABOUT``
        code. ``answer`` (your
        draft final answer): ``answer_not_in_plan`` lists, per file, the
        declarations it names that the plan does not change (no step
        targets or reaches them); add a step for each that really
        changes, or leave it out. ``answer_omits`` lists the places the
        plan decided change or covered that the answer leaves out, and
        ``answer_undecided`` the places still open in files the answer
        names: name or decide each. With ``report`` and
        ``parts=["final_answer"]`` too, ``final_answer`` is the answer
        to hand in (a report names it, given when asked), written from the plan
        alone: each place your draft names is first recorded in the plan
        as changing, with the draft's line as its reason
        (``answer_recorded``); then every place a step names or a
        decision says changes, and the places the change forces or
        reaches in files the plan changes with no decision yet (they
        count as changing). The plan keeps the checked draft: to
        check again, send only the lines of the files you changed (they
        replace those files' lines), or answer="same" to check the kept
        draft as it is. A reply longer than the server's reply limit
        keeps the first lines of its longest parts and ends with
        ``more`` (how many lines of which parts follow): ``more=true``
        lists them, oldest first."""
        from ..planning import loop as plan_loop

        if more:
            return _held.next(plan, _MORE_HOW.format(plan=plan))
        try:
            reply = await plan_loop.check_plan_soon(
                ctx.request_context.lifespan_context,
                plan,
                snapshot_id=snapshot_id,
                report=report,
                diff=diff or None,
                full=full,
                parts=parts,
                answer=answer or None,
            )
        except ValueError as error:
            return {"status": "invalid_input", "error": str(error)[:500]}
        # A check gives the plan as it is now: lines held from an earlier
        # reply for a part it gives whole are out of date.
        return _fit(reply, plan, current=plan_loop.whole_part)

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
            from ..planning.edit_check import check_edit, check_working_copy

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
                from ..query.service import sibling_sentences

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
                from ..planning.edit_check import report_text

                return report_text(report)
            report.pop("sibling_lines", None)
            return report

    if os.environ.get("DEEPTHOUGHT_ALLOW_DATABASE_SCOPE_CYPHER") == "1":
        # Results come back as JSON rows unless the server is started with
        # DEEPTHOUGHT_QUERY_FORMAT=text; a call can still ask for either.
        default_format = os.environ.get("DEEPTHOUGHT_QUERY_FORMAT", "json")
        if default_format not in ("json", "text"):
            raise ValueError("DEEPTHOUGHT_QUERY_FORMAT must be json or text")

        from ..query.query_guide import GUIDE

        @server.tool(description=GUIDE)
        async def queryGraph(
            ctx: Context,
            repository_id: str | None = None,
            snapshot_id: str | None = None,
            query: str = "",
            parameters: dict | None = None,
            max_elements: Annotated[int, Field(ge=1, le=100)] = 20,
            format: Literal["json", "text"] | None = None,
            outline: Annotated[
                str | None,
                Field(
                    description=(
                        "A file path: what the file declares, one line each "
                        "with its lines, header and how many places in other "
                        "files use it. Instead of listing a file with the "
                        "shell. No query needed."
                    )
                ),
            ] = None,
            uses: Annotated[
                str | None,
                Field(
                    description=(
                        "file:line of a declaration, or a name it declares: "
                        "every place that uses it (for a type, any of its "
                        "members), each with the line of code where the use "
                        "is. Instead of searching the code for the name. No "
                        "query needed."
                    )
                ),
            ] = None,
            code: Annotated[
                str | None,
                Field(
                    description=(
                        "file:line inside a declaration, or a name it "
                        "declares: that declaration's code with its line "
                        "numbers. Instead of printing a range of the file "
                        "with the shell. No query needed."
                    )
                ),
            ] = None,
        ):  # No return annotation: FastMCP would wrap a dict-or-text union;
            # JSON rows are returned with their structured content below.
            """Run bounded read-only Cypher in an explicitly dedicated snapshot database.

            The tool's description is ``query_guide.GUIDE``: when to ask the
            graph instead of the shell, and worked queries. format "text"
            writes the rows as short sentences with a closing coverage line;
            "json" returns status, items, returned and truncated. ``outline``
            and ``uses`` answer the two navigation questions as text
            (``navigation``), without a query. ``snapshot_id`` left out
            reads the repository's newest complete snapshot, and
            ``repository_id`` may be left out too when the database holds
            one repository.
            """
            service = ctx.request_context.lifespan_context
            if not repository_id:
                repository_id, newest = await service.sole_snapshot()
                snapshot_id = snapshot_id or newest
            elif not snapshot_id:
                listed = await service.list_snapshots(repository_id, limit=1)
                if not listed["items"]:
                    raise ValueError(f"no complete snapshot of {repository_id}")
                snapshot_id = listed["items"][0]["snapshot_id"]
            if outline or uses or code:
                from ..query import navigation

                parts = []
                if code:
                    parts.append(
                        await navigation.code(service, repository_id, snapshot_id, code)
                    )
                if outline:
                    parts.append(
                        await navigation.outline(
                            service, repository_id, snapshot_id, outline
                        )
                    )
                if uses:
                    parts.append(
                        await navigation.users(
                            service, repository_id, snapshot_id, uses
                        )
                    )
                return "\n\n".join(parts)
            if not query:
                raise ValueError(
                    "Give a query, or outline=file, uses=file:line or code=file:line"
                )
            parameters = parameters or {}
            if (format or default_format) == "text":
                text = await service.query_cypher_text(
                    query,
                    parameters,
                    repository_id,
                    snapshot_id=snapshot_id,
                    allow_database_scope=True,
                    limit=max_elements,
                )
                if isinstance(text, str) and _walks(query) and _empty_text(text):
                    text += "\n" + _BLAST_HINT
                return text
            rows = await service.query_cypher(
                query,
                parameters,
                repository_id,
                snapshot_id=snapshot_id,
                allow_database_scope=True,
                limit=max_elements,
            )
            if isinstance(rows, dict) and not rows.get("returned") and _walks(query):
                rows["hint"] = _BLAST_HINT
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
    from deepthought.analysis.tools.tree_sitter.syntax import (
        GrammarMissing,
        require_grammars,
    )

    try:
        # Without a grammar the planner reads code differently and asks
        # different questions: refuse to serve rather than answer so.
        require_grammars()
    except GrammarMissing as error:
        import sys

        print(f"DeepThought: cannot start: {error}", file=sys.stderr)
        raise SystemExit(1) from error
    try:
        instructions = asyncio.run(startup_instructions())
    except Exception as error:  # The tools still work; say why there is no map.
        import sys

        print(f"DeepThought: no graph map at startup: {error}", file=sys.stderr)
        instructions = None
    create_server(instructions).run(transport="stdio")


# A path query that finds nothing is often an impact question: say which
# tool walks every kind of link at once.
_BLAST_HINT = (
    "Nothing matched this path query. For what a change, a stopped service "
    "or a changed setting reaches, call getBlastRadius(subject=...) first: "
    "one call follows calls, contracts, data, messages and deploy settings "
    "across services and lists every place."
)


def _walks(query):
    """Whether a Cypher query follows variable-length paths."""
    text = query.lower()
    return "shortestpath" in text or "*" in text.replace("count(*)", "")


def _empty_text(text):
    return text.lstrip().lower().startswith(("no ", "0 ", "nothing"))


if __name__ == "__main__":
    main()
