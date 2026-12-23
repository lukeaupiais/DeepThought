"""What the live pane reads from the graph, beyond the viewer's own views."""

from ..maps.architecture import runnable
from ..maps.system import SystemViews

# A name more files than this declare says nothing about where the agent looks.
SAME_NAME = 8


class PaneViews(SystemViews):
    async def plan_home(self, plan_id):
        """``{repo, snapshot, head}`` of a plan's draft, or None."""
        from deepthought.planning import layer

        head, _ = await layer.read(self._plans_service(), plan_id)
        return head

    async def plan_export(self, repo_url, snapshot_id, plan_id):
        """The plan's draft as it stands now (``planning.loop.export_plan``)."""
        from deepthought.planning import loop

        service = self._plans_service()
        # The agent's own process holds the plan too: read what it stored.
        loop._plans(service).pop(plan_id, None)
        export = await loop.export_plan(service, plan_id)
        if export.get("layer"):
            await self._layer_files(repo_url, snapshot_id, export["layer"])
        return export

    async def drawn_parts(self, repo_url, snapshot_id):
        """The parts of the system as every view draws them, and the part
        each component is folded into."""
        service_map, roles = await self._architecture_inputs(repo_url, snapshot_id)
        boxes, fold, _ = runnable(service_map, roles)
        return boxes, fold

    async def commit_of(self, repo_url, snapshot_id):
        """The commit the snapshot was read from, when it is linked to one."""
        rows = await self._rows(
            "MATCH (s:AnalysisSnapshot {repo_url:$repo_url,"
            "snapshot_id:$snapshot_id}) "
            "RETURN coalesce(s.source_commits, []) AS commits",
            repo_url,
            snapshot_id,
        )
        commits = rows[0]["commits"] if rows else []
        return commits[-1] if commits else None

    async def declared_at(self, repo_url, snapshot_id, keys):
        """Where the nodes ``keys`` are written: ``({key: (first, last)} of
        code, {key: files declaring it} of contracts)``."""
        if not keys:
            return {}, {}
        spans = {
            r["key"]: (r["first"], r["last"])
            for r in await self._rows(
                "MATCH (n:Symbol {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
                "WHERE n.qualified_name IN $keys "
                # A node the compiler's index made spans its name only: the
                # declaration on its line has the whole range.
                "OPTIONAL MATCH (d:Symbol {repo_url:$repo_url,"
                "snapshot_id:$snapshot_id,file_path:n.file_path,"
                "start_line:n.start_line}) "
                "WITH n, max(d.end_line) AS last "
                "WHERE n.start_line IS NOT NULL "
                "RETURN n.qualified_name AS key, n.start_line AS first, "
                "coalesce(last, n.start_line) AS last",
                repo_url,
                snapshot_id,
                keys=keys,
            )
        }
        declared = {}
        for r in await self._rows(
            "MATCH (k:Contract {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
            "WHERE k.qualified_name IN $keys "
            "OPTIONAL MATCH (f:GraphNode)-[:DECLARES|MAPS_TO]->(k) "
            "RETURN k.qualified_name AS key, "
            "[p IN collect(DISTINCT coalesce(f.file_path, f.path)) "
            "WHERE p IS NOT NULL] AS files",
            repo_url,
            snapshot_id,
            keys=keys,
        ):
            declared[r["key"]] = set(r["files"])
        return spans, declared

    async def named(self, repo_url, snapshot_id, names):
        """What each of ``names`` is, as an agent writes it (a qualified
        name, a short name, a file, ``file:line`` or a contract):
        ``{name: (files, contract ids)}``."""
        bare = {}
        for name in names:
            path, sep, line = name.rpartition(":")
            bare.setdefault(path if sep and line.isdigit() else name, []).append(name)
        found = {name: (set(), set()) for name in names}
        for r in await self._rows(
            "MATCH (n:Symbol {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
            "WHERE n.file_path IS NOT NULL AND (n.qualified_name IN $names "
            "OR n.name IN $names OR n.display_name IN $names) "
            "WITH CASE WHEN n.qualified_name IN $names THEN n.qualified_name "
            "WHEN n.name IN $names THEN n.name ELSE n.display_name END AS name, "
            "collect(DISTINCT n.file_path) AS files "
            "WHERE size(files) <= $most RETURN name, files "
            "UNION "
            "MATCH (f:File {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
            "WHERE f.file_path IN $names "
            "RETURN f.file_path AS name, [f.file_path] AS files",
            repo_url,
            snapshot_id,
            names=list(bare),
            most=SAME_NAME,
        ):
            for name in bare[r["name"]]:
                found[name][0].update(r["files"])
        for r in await self._rows(
            "MATCH (k:Contract {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
            # The last part of its id is the name people use: a topic without
            # the broker in front of it, say.
            "WITH k, [k.qualified_name, k.name, k.display_name, "
            "split(k.qualified_name, '::')[-1]] AS called "
            "WHERE any(n IN called WHERE n IN $names) "
            "RETURN k.qualified_name AS id, "
            "[n IN called WHERE n IN $names] AS names",
            repo_url,
            snapshot_id,
            names=list(bare),
        ):
            for given in r["names"]:
                for name in bare[given]:
                    found[name][1].add(r["id"])
        return found
