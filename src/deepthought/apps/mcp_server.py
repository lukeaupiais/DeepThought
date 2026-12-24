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
    "Plan the way a developer thinks it through, one decision at a time:\n"
    "1. Open the plan with editPlan(intent=..., about=[the data, types or "
    "functions it is about]). The reply shows who writes, reads and calls "
    "each, and the entry points above them.\n"
    "2. Take a step where the change is thought about (editPlan op, target, "
    "note). Each reply states what that step reaches: what must change "
    "with it, the same job done elsewhere, questions about inputs and "
    "stored data. It covers only that call.\n"
    "3. Answer with more steps, or say what you decide about a line in "
    'your own words: editPlan(decide=[{{"places": [name], "reason": '
    "...}}]). Your words are recorded beside the graph's fact.\n"
    "4. checkPlan shows the whole plan when you want to step back.\n"
    "{report}"
)
# The last step: the engine writes the answer from the plan.
REPORT_BY_ENGINE = (
    "5. checkPlan(report=true) is the plan on one screen; "
    'checkPlan(report=true, parts=["final_answer"]) writes the answer '
    "from it. Give that as your answer; to change a line, change the plan."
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
    # ``replaces`` given beside ``steps`` (and no ``op``) is said of the
    # steps: they replace those ids together.
    shared = fields.get("replaces") if not op else None
    for i, one in enumerate(steps or ()):
        one = dict(one)
        if shared and i == 0 and not one.get("replaces"):
            one["replaces"] = shared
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


# Tells the agent about the page that follows it, while no one has it open.
PANE_NOTE = (
    "The person can watch this plan on a live map at {url}. If this app has a "
    "browser pane you can open, open that address there once, then go on; "
    "otherwise give the person the link."
)


def create_server(instructions=None, *, session=None, pane=None):
    """The MCP server. ``session`` (``viewer.pane.session.Session``) is told
    of every tool call as it starts and ends; ``pane`` is the live pane
    drawing it (``viewer.pane.service.PaneThread``)."""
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

    class Server(FastMCP):
        async def call_tool(self, name, arguments):
            if session is None:
                return await super().call_tool(name, arguments)
            step = session.start(name, arguments)
            try:
                reply = await super().call_tool(name, arguments)
            except BaseException:
                session.finish(step, failed=True)
                raise
            session.finish(step, reply)
            return reply

    server = Server(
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
    ) -> dict | str:
        """Every place a change or a failure reaches, across files and services.

        ``subject``: a qualified name, ``file:line``, a file, a contract
        (``GET /api/x``, a gRPC method, a table) or a shared resource (a
        datastore, a message destination, a configuration key, a deployed
        service by name). The reply says in one sentence what it reaches,
        then the code using it directly (by file), the entry points where
        users meet it, and the rest counted per component.

        - ``group`` (a component, ``tests``, ``mocks`` or ``unlinked``):
          all of one group.
        - ``failure=true``: walk it as a failure; callers that handle the
          error stop the walk.
        - ``guard`` (an access, tenancy or feature check, or several): only
          what reaches the subject without passing through it, and where
          that data goes out.
        - ``exclude_tests=true``: leave test code out.

        While planning, who writes, reads or calls one thing is shorter
        from ``editPlan(plan, about=[name])``: the direct users and the
        entry points above them, a few lines per name.
        """
        answer = await ctx.request_context.lifespan_context.get_blast_radius(
            subject,
            repository_id,
            snapshot_id=snapshot_id,
            exclude_tests=exclude_tests,
            group=group,
            failure=failure,
            guard=guard,
        )
        if isinstance(answer, dict) and answer.get("rings") and not guard:
            return answer["says"] + "\n\n" + answer["rings"]
        return answer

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
        replaces: str | list[str] | None = None,
        remove_step: str | list[str] | None = None,
        decide: list[str | dict] | None = None,
        steps: list[dict] | None = None,
        reason: str | None = None,
        revert: str | None = None,
        document: dict | None = None,
        about: list[str] | None = None,
    ) -> dict | str:
        """Plan a change in rounds. You decide; each reply states what the
        graph knows about the decision you just made.

        Open: ``intent`` (the goal) and ``about`` (the data, types or
        functions it is about; a short name means every declaration called
        that). The reply shows who writes, reads and calls each, what it
        holds, and the routes above it.

        Then one change per call:
        - a step: ``op`` on ``target`` with a ``note``. ``op`` is
          ``change_behaviour`` (header stays), ``change_signature`` (with
          ``signature``), ``rename``, ``move``, ``remove``, ``replace``, or
          ``add`` (with ``kind``, ``name`` and ``uses``: existing code it
          calls, [] for none). ``steps=[...]`` adds several;
          ``replaces`` (step ids) rewords earlier steps.
        - ``decide=[{"places": [...], "reason": ...}]``: what you decide
          about lines a reply printed, by the name it prints, in your own
          words. It is recorded beside the graph's fact.
        - ``remove_step`` (step ids) or ``revert`` (a commit id).
        - ``about=[names]`` alone: the same picture for more names, any
          time; the plan is unchanged.

        Each reply covers what that call changed. ``checkPlan`` shows the
        whole plan; ``checkPlan(report=true)`` is the plan to hand on.
        """
        if intent and not plan and not op and not steps and (target or targets):
            # Opening with the code the change is about: that is what the
            # goal is about.
            about = [*(about or []), *[t for t in [target, *(targets or [])] if t]]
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
                replaces=replaces,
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
            service = ctx.request_context.lifespan_context
            reply = await plan_loop.edit_plan(
                service,
                plan=plan,
                repo_url=repository_id,
                snapshot_id=snapshot_id,
                intent=intent,
                steps=step,
                remove_step=remove_step,
                decide=decide,
                reason=reason,
                revert=revert,
                document=document,
                about=about,
            )
            if document is not None:
                return _fit(reply, plan)
            text = await plan_loop.round_text(service, plan, reply)
            if intent and not plan and pane is not None and pane.url and not pane.open:
                text = f"{text}\n\n{PANE_NOTE.format(url=pane.url)}"
            return text
        except ValueError as error:
            return {"status": "invalid_input", "error": str(error)[:500]}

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
    ) -> dict | str:
        """Where the plan stands, as one round: what is still open, what
        changed since the last check, and decisions the graph now
        contradicts.

        - ``report=true``: the whole plan once, for the hand-off, a
          screen long; ``full=true`` gives every line uncut.
          ``parts=["final_answer"]`` is the answer written from the plan;
          fix a wrong line in the plan, not in the text.
        - ``answer``: your draft answer; the reply lists what it names
          that the plan does not change and what it leaves out.
        - ``diff``: proposed .proto or OpenAPI files, checked for
          breaking changes.
        - ``snapshot_id``: re-read the plan on a newer snapshot.
        - ``more=true``: the rest of a reply cut at the size limit.
        """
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
        if report and not (diff or answer):
            # The report is the hand-off: the plan as it stands, a screen;
            # parts by name, or every line, as plain text.
            if parts:
                return plan_loop.parts_text(reply, parts)
            return await plan_loop.report_text(
                ctx.request_context.lifespan_context, plan, everything=full
            )
        if not (report or diff or answer or parts or full):
            # Between steps a check is one more round: the plan as it
            # stands, in piles.
            return await plan_loop.round_text(
                ctx.request_context.lifespan_context, plan, reply, whole=True
            )
        # A check gives the plan as it is now: lines held from an earlier
        # reply for a part it gives whole are out of date.
        return _fit(reply, plan, current=plan_loop.whole_part)

    @server.tool()
    async def checkPlanImplementation(
        ctx: Context,
        plan: str | None = None,
        edits: list[dict] | None = None,
        repository_id: str | None = None,
        snapshot_id: str | None = None,
        diff: str = "",
        title: str | None = None,
        max_elements: Annotated[int, Field(ge=1, le=500)] = 50,
    ) -> dict:
        """Check code written for a plan against that plan.

        ``plan`` is the id editPlan gave: nothing else is needed. For a
        plan written elsewhere give ``edits``, ``repository_id`` and
        ``snapshot_id`` instead. ``diff`` is the implementation as a unified
        diff against the snapshot's source (paths relative to the repository
        root, as `git diff` writes them); without it, the implementation is
        what the folder you work in changes, new files included. Each changed
        line is mapped to the innermost declaration of the snapshot that
        holds it.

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
        from ..planning import loop as plan_loop

        workspace = workspace_setting()
        service = ctx.request_context.lifespan_context
        try:
            if plan:
                (
                    repository_id,
                    snapshot_id,
                    planned,
                ) = await plan_loop.implementation_edits(service, plan)
            elif edits and repository_id and snapshot_id:
                planned = {"title": title, "edits": edits}
            else:
                raise ValueError(
                    "give plan, or edits with repository_id and snapshot_id"
                )
            if not diff.strip() and workspace is None:
                diff = await _folder_diff(service, repository_id, snapshot_id)
            return await service.gate_plan(
                planned,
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
    session, pane = live_pane()
    if pane is not None and pane.url:
        instructions = (
            f"{instructions or FALLBACK_INSTRUCTIONS}\n\nThe live map of this "
            f"chat's planning is at {pane.url}."
        )
    create_server(instructions, session=session, pane=pane).run(transport="stdio")


async def _folder_diff(service, repository_id, snapshot_id):
    """What the folder the agent works in changes since the commit the
    snapshot was read from."""
    from .viewer.pane.service import working_diff, workspace_folder

    folder = workspace_folder()
    if folder is None:
        raise ValueError("no folder to read edits from: give diff")
    described = await service.describe_snapshot(repository_id, snapshot_id=snapshot_id)
    commits = (described["items"] or [{}])[0].get("commits") or [None]
    diff = await asyncio.to_thread(working_diff, folder, commits[-1])
    if not diff.strip():
        raise ValueError(f"{folder} has no edits to check")
    return diff


def live_pane():
    """The session record and the pane that draws it, started; ``(None,
    None)`` when no pane is wanted (``DEEPTHOUGHT_PANE=off``)."""
    from .viewer.pane.service import (
        PaneThread,
        first_port,
        pane_wanted,
        workspace_folder,
    )
    from .viewer.pane.session import Session

    if not pane_wanted():
        return None, None
    session = Session()
    try:
        pane = PaneThread(
            session,
            connection_settings(),
            port=first_port(),
            workspace=workspace_folder(),
        )
    except ValueError as error:  # The tools still work; say why.
        import sys

        print(f"DeepThought: no live pane: {error}", file=sys.stderr)
        return None, None
    pane.start()
    return session, pane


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
