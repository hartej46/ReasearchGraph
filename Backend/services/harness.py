import asyncio
import json
import uuid

from core.llm import call_llm_json, verify_code_execution
from core.ws import ws_manager
from services import project_sandbox
from services.agents import get_free_position
from services.node_verifier import verify_candidate_items
from services.paper_scaffold import (
    META_FILENAME,
    load_paper_sandbox_meta,
    run_paper_autopilot,
    run_verify_and_fix_loop_on_sandbox,
)
from services.sandbox import run_general_experiment
from services.tools import (
    fetch_url,
    search_arxiv,
    search_github,
    search_huggingface,
    web_search,
)

ALLOWED_NODE_TYPES = {
    "paper",
    "question",
    "dataset",
    "code",
    "experiment",
    "result",
    "error_fix",
    "note",
    "group",
}

READ_TOOLS = {
    "fetch_url",
    "search_arxiv",
    "search_huggingface",
    "search_github",
    "web_search",
    "get_node_context",
    "list_sandbox_files",
    "read_sandbox_file",
}

MUTATION_TOOLS = {
    "create_node",
    "update_node",
    "connect_nodes",
    "update_edge_review",
    "delete_node",
    "delete_edge",
    "run_experiment",
    "build_sandbox",
    "write_sandbox_file",
    "install_sandbox_deps",
    "run_sandbox_script",
    "verify_sandbox_loop",
}


def _safe_json_loads(raw: str | None, fallback):
    if not raw:
        return fallback
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, type(fallback)) else fallback
    except Exception:
        return fallback


def _resolve_ref_id(
    workspace_id: str,
    value: str | None,
    db,
    ref_map: dict[str, str] | None = None,
    *,
    require_existing: bool = False,
) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    ref_key = raw[1:].strip() if raw.startswith("$") else raw
    if ref_map:
        if raw in ref_map:
            return ref_map[raw]
        if ref_key in ref_map:
            return ref_map[ref_key]

    with db.cursor() as cur:
        if not raw.startswith("$"):
            cur.execute(
                "SELECT id FROM nodes WHERE id = %s AND workspace_id = %s",
                (raw, workspace_id),
            )
            exact = cur.fetchone()
            if exact is not None:
                return exact["id"]

        cur.execute(
            "SELECT id, title, url, metadata_json FROM nodes WHERE workspace_id = %s ORDER BY created_at DESC LIMIT 120",
            (workspace_id,),
        )
        rows = cur.fetchall()
        for row in rows:
            meta = _safe_json_loads(row.get("metadata_json"), {})
            if str(meta.get("ref") or "").strip() == ref_key:
                return row["id"]

        # Match arXiv IDs or titles if LLM passed an arXiv id/URL/title instead of UUID
        needle = ref_key.lower()
        for row in rows:
            url_val = str(row.get("url") or "").lower()
            title_val = str(row.get("title") or "").lower()
            if needle and ((len(needle) >= 6 and needle in url_val) or needle == title_val):
                return row["id"]

    return "" if require_existing else raw


def _collect_connected_context(workspace_id: str, node_id: str, db) -> dict:
    with db.cursor() as cur:
        cur.execute(
            "SELECT id, type, title, url, content, tags_json, metadata_json, pos_x, pos_y FROM nodes WHERE id = %s AND workspace_id = %s",
            (node_id, workspace_id),
        )
        node = cur.fetchone()
        if node is None:
            return {"error": f"Node '{node_id}' not found"}

        cur.execute(
            """
            SELECT e.id AS edge_id, e.source_id, e.target_id, e.label,
                   n.id AS peer_id, n.type AS peer_type, n.title AS peer_title,
                   n.url AS peer_url, n.content AS peer_content, n.metadata_json AS peer_metadata
            FROM edges e
            JOIN nodes n
              ON n.id = CASE WHEN e.target_id = %s THEN e.source_id ELSE e.target_id END
            WHERE e.workspace_id = %s AND (e.target_id = %s OR e.source_id = %s)
            """,
            (node_id, workspace_id, node_id, node_id),
        )
        edges = cur.fetchall()

    upstream = []
    downstream = []
    for row in edges:
        item = {
            "node_id": row["peer_id"],
            "type": row["peer_type"],
            "title": row["peer_title"],
            "url": row.get("peer_url") or "",
            "edge_label": row.get("label") or "relates_to",
            "content": (row.get("peer_content") or "")[:1200],
            "metadata": _safe_json_loads(row.get("peer_metadata"), {}),
        }
        if row["target_id"] == node_id:
            upstream.append(item)
        else:
            downstream.append(item)

    scope_id = project_sandbox.resolve_scope_id(workspace_id, node_id if node["type"] == "code" else None)
    sandbox_files = []
    try:
        if project_sandbox.get_workspace_dir(scope_id, create=False).exists():
            sandbox_files = [f for f in project_sandbox.list_files(scope_id) if f != META_FILENAME]
    except Exception:
        pass

    return {
        "node": {
            "id": node["id"],
            "type": node["type"],
            "title": node["title"],
            "url": node.get("url") or "",
            "content": (node.get("content") or "")[:2000],
            "tags": _safe_json_loads(node.get("tags_json"), []),
            "metadata": _safe_json_loads(node.get("metadata_json"), {}),
        },
        "upstream_inputs": upstream,
        "downstream_outputs": downstream,
        "sandbox_files": sandbox_files,
    }


def _sync_upstream_context_file(workspace_id: str, sandbox_node_id: str | None, db) -> str:
    scope_id = project_sandbox.resolve_scope_id(workspace_id, sandbox_node_id)
    upstream_nodes = []
    if sandbox_node_id:
        ctx = _collect_connected_context(workspace_id, sandbox_node_id, db)
        if "error" not in ctx:
            upstream_nodes = ctx.get("upstream_inputs") or []
    else:
        with db.cursor() as cur:
            cur.execute(
                "SELECT id, type, title, url, content, metadata_json FROM nodes WHERE workspace_id = %s ORDER BY created_at DESC LIMIT 20",
                (workspace_id,),
            )
            for row in cur.fetchall():
                upstream_nodes.append(
                    {
                        "node_id": row["id"],
                        "type": row["type"],
                        "title": row["title"],
                        "url": row.get("url") or "",
                        "content": (row.get("content") or "")[:1000],
                        "metadata": _safe_json_loads(row.get("metadata_json"), {}),
                    }
                )

    payload = {
        "workspace_id": workspace_id,
        "sandbox_node_id": sandbox_node_id,
        "upstream_nodes": upstream_nodes,
    }
    project_sandbox.write_file(scope_id, "upstream_context.json", json.dumps(payload, indent=2))
    return scope_id


def _snapshot_graph(workspace_id: str, db) -> dict:
    with db.cursor() as cur:
        cur.execute(
            "SELECT id, type, title, url, content, tags_json, metadata_json FROM nodes WHERE workspace_id = %s ORDER BY created_at ASC",
            (workspace_id,),
        )
        nodes = [dict(r) for r in cur.fetchall()]
        cur.execute(
            "SELECT id, source_id, target_id, label, status FROM edges WHERE workspace_id = %s",
            (workspace_id,),
        )
        edges = [dict(r) for r in cur.fetchall()]

    compact_nodes = [
        {
            "id": n["id"],
            "type": n["type"],
            "title": n["title"],
            "url": n.get("url") or "",
            "content": (n.get("content") or "")[:450],
            "tags": n.get("tags_json") or "[]",
            "metadata": (n.get("metadata_json") or "{}")[:350],
        }
        for n in nodes
    ]
    sandbox_files = []
    try:
        ws_dir = project_sandbox.get_workspace_dir(workspace_id, create=False)
        if ws_dir.exists():
            sandbox_files = [f for f in project_sandbox.list_files(workspace_id) if f != META_FILENAME]
    except Exception:
        pass
    return {"nodes": compact_nodes, "edges": edges, "sandbox_files": sandbox_files}


def _agent_for_tool(tool_name: str) -> str:
    if tool_name in {"build_sandbox", "write_sandbox_file", "install_sandbox_deps", "run_sandbox_script", "run_experiment"}:
        return "agent_coder"
    if tool_name in {"verify_sandbox_loop"}:
        return "agent_verifier"
    if tool_name in {"create_node", "update_node", "connect_nodes", "update_edge_review"}:
        return "agent_reader"
    return "agent_planner"


def _format_action_label(tool: str, args: dict) -> str:
    if tool == "create_node":
        ntype = str(args.get("type") or "note").upper()
        title = args.get("title", "Untitled")
        return f"[CREATE {ntype}] {title}"
    if tool == "update_node":
        return f"[UPDATE NODE] {str(args.get('node_id') or '')[:12]} — {args.get('title') or 'Edit content/note'}"
    if tool == "connect_nodes":
        return f"[CONNECT] {str(args.get('source_id') or '')[:10]} --({args.get('label', 'relates_to')})--> {str(args.get('target_id') or '')[:10]}"
    if tool == "update_edge_review":
        return f"[REVIEW LINK] {args.get('label', 'relates_to')}"
    if tool == "delete_node":
        return f"[DELETE NODE] {args.get('node_id', '')}"
    if tool == "delete_edge":
        return f"[DELETE EDGE] {args.get('edge_id', '')}"
    if tool == "run_experiment":
        goal_text = str(args.get("goal") or "Workspace sandbox experiment").strip()
        return f"[RUN EXPERIMENT] {goal_text[:100]}"
    if tool == "build_sandbox":
        return f"[BUILD SANDBOX] {str(args.get('goal') or args.get('paper_node_id') or 'Paper reproduction')[:90]}"
    if tool == "write_sandbox_file":
        return f"[WRITE FILE] {args.get('path', 'main.py')}"
    if tool == "install_sandbox_deps":
        return "[INSTALL DEPS] requirements.txt"
    if tool == "run_sandbox_script":
        return f"[RUN SCRIPT] {args.get('entry_file', 'main.py')}"
    if tool == "verify_sandbox_loop":
        return f"[VERIFY & FIX LOOP] {str(args.get('sandbox_node_id') or 'sandbox')[:24]}"
    return f"[{tool.upper()}]"


async def execute_harness_action(
    workspace_id: str,
    payload: dict,
    db,
    llm_config: dict | None = None,
    verifier_config: dict | None = None,
    ref_map: dict[str, str] | None = None,
    goal: str = "",
) -> dict:
    """Execute a validated JSON canvas or sandbox mutation action against PostgreSQL."""
    tool = payload.get("tool")
    args = payload.get("args") or {}
    if tool not in MUTATION_TOOLS:
        raise ValueError(f"Unsupported harness action: {tool}")

    if tool == "create_node":
        node_id = uuid.uuid4().hex
        node_type = str(args.get("type") or "note").lower()
        if node_type not in ALLOWED_NODE_TYPES:
            node_type = "note"
        title = str(args.get("title") or "Untitled Note").strip()[:240]
        url = str(args.get("url") or "").strip()
        content = str(args.get("content") or "").strip()
        tags = args.get("tags") if isinstance(args.get("tags"), list) else []
        ref_name = str(args.get("ref") or "").strip().lstrip("$")

        raw_connect_to = args.get("connect_to_id")
        connect_to = _resolve_ref_id(workspace_id, raw_connect_to, db, ref_map=ref_map) if raw_connect_to else ""

        metadata = {}
        if isinstance(args.get("metadata"), dict):
            metadata.update(args["metadata"])
        if isinstance(args.get("parameters"), dict):
            metadata["parameters"] = args["parameters"]
        if ref_name:
            metadata["ref"] = ref_name
        if node_type == "code":
            metadata.setdefault("sandbox_node_id", node_id)

        base_x, base_y = 140.0, 140.0
        with db.cursor() as cur:
            parent_row = None
            if connect_to:
                cur.execute(
                    "SELECT id, type, title, url, content, metadata_json, pos_x, pos_y FROM nodes WHERE id = %s AND workspace_id = %s",
                    (connect_to, workspace_id),
                )
                parent_row = cur.fetchone()
                if parent_row is not None:
                    base_x = float(parent_row.get("pos_x") or 140.0) + 340.0
                    base_y = float(parent_row.get("pos_y") or 140.0)
                    metadata["inputs_from"] = [
                        {
                            "node_id": parent_row["id"],
                            "type": parent_row["type"],
                            "title": parent_row["title"],
                            "url": parent_row.get("url") or "",
                            "edge_label": str(args.get("edge_label") or "relates_to"),
                            "parameters": _safe_json_loads(parent_row.get("metadata_json"), {}).get("parameters", {}),
                        }
                    ]

            pos_x, pos_y = await get_free_position(workspace_id, base_x, base_y, db)
            cur.execute(
                """
                INSERT INTO nodes (id, workspace_id, type, title, url, content, metadata_json, tags_json, pos_x, pos_y)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    node_id,
                    workspace_id,
                    node_type,
                    title,
                    url,
                    content,
                    json.dumps(metadata),
                    json.dumps(tags),
                    pos_x,
                    pos_y,
                ),
            )

            if parent_row is not None:
                cur.execute(
                    """
                    INSERT INTO edges (id, workspace_id, source_id, target_id, label, is_ai_suggested, status)
                    VALUES (%s, %s, %s, %s, %s, TRUE, 'accepted')
                    """,
                    (
                        uuid.uuid4().hex,
                        workspace_id,
                        connect_to,
                        node_id,
                        str(args.get("edge_label") or "relates_to"),
                    ),
                )
        db.commit()

        if ref_map is not None and ref_name:
            ref_map[ref_name] = node_id
            ref_map[f"${ref_name}"] = node_id

        if node_type == "code":
            try:
                _sync_upstream_context_file(workspace_id, node_id, db)
            except Exception:
                pass

        return {"tool": tool, "node_id": node_id, "title": title, "ref": ref_name or None, "connected_to": connect_to or None}

    if tool == "update_node":
        node_id = _resolve_ref_id(workspace_id, args.get("node_id"), db, ref_map=ref_map)
        if not node_id:
            raise ValueError("node_id is required for update_node")
        with db.cursor() as cur:
            cur.execute(
                "SELECT title, url, content, tags_json, metadata_json FROM nodes WHERE id = %s AND workspace_id = %s",
                (node_id, workspace_id),
            )
            existing = cur.fetchone()
            if existing is None:
                raise ValueError(f"Node '{node_id}' not found")

            new_title = str(args["title"]).strip() if args.get("title") else existing["title"]
            new_url = str(args["url"]).strip() if args.get("url") is not None else existing["url"]
            new_content = existing["content"] or ""
            if args.get("content") is not None:
                new_content = str(args["content"])
            elif args.get("append_note"):
                note_text = str(args["append_note"]).strip()
                new_content = f"{new_content}\n\n[Agent Note] {note_text}".strip()

            new_tags = (
                json.dumps(args["tags"])
                if isinstance(args.get("tags"), list)
                else existing["tags_json"]
            )
            meta = _safe_json_loads(existing.get("metadata_json"), {})
            if isinstance(args.get("parameters"), dict):
                merged_params = dict(meta.get("parameters") or {})
                merged_params.update(args["parameters"])
                meta["parameters"] = merged_params
            cur.execute(
                """
                UPDATE nodes
                SET title = %s, url = %s, content = %s, tags_json = %s, metadata_json = %s
                WHERE id = %s AND workspace_id = %s
                """,
                (new_title, new_url, new_content, new_tags, json.dumps(meta), node_id, workspace_id),
            )
        db.commit()
        return {"tool": tool, "node_id": node_id}

    if tool == "connect_nodes":
        src = _resolve_ref_id(workspace_id, args.get("source_id"), db, ref_map=ref_map)
        tgt = _resolve_ref_id(workspace_id, args.get("target_id"), db, ref_map=ref_map)
        label = str(args.get("label") or "relates_to").strip()[:80]
        if not src or not tgt:
            raise ValueError("source_id and target_id are required")
        edge_id = uuid.uuid4().hex
        with db.cursor() as cur:
            cur.execute(
                "SELECT id, type, title, url, metadata_json FROM nodes WHERE workspace_id = %s AND id IN (%s, %s)",
                (workspace_id, src, tgt),
            )
            found_rows = {r["id"]: r for r in cur.fetchall()}
            if src not in found_rows or tgt not in found_rows:
                raise ValueError("One or both nodes do not exist in this workspace")
            cur.execute(
                """
                INSERT INTO edges (id, workspace_id, source_id, target_id, label, is_ai_suggested, status)
                VALUES (%s, %s, %s, %s, %s, TRUE, 'accepted')
                """,
                (edge_id, workspace_id, src, tgt, label),
            )
            # Propagate upstream summary metadata into downstream node
            src_row = found_rows[src]
            tgt_row = found_rows[tgt]
            tgt_meta = _safe_json_loads(tgt_row.get("metadata_json"), {})
            inputs_from = list(tgt_meta.get("inputs_from") or [])
            if not any(item.get("node_id") == src for item in inputs_from if isinstance(item, dict)):
                inputs_from.append(
                    {
                        "node_id": src,
                        "type": src_row["type"],
                        "title": src_row["title"],
                        "url": src_row.get("url") or "",
                        "edge_label": label,
                        "parameters": _safe_json_loads(src_row.get("metadata_json"), {}).get("parameters", {}),
                    }
                )
            tgt_meta["inputs_from"] = inputs_from
            cur.execute(
                "UPDATE nodes SET metadata_json = %s WHERE id = %s AND workspace_id = %s",
                (json.dumps(tgt_meta), tgt, workspace_id),
            )
        db.commit()
        if found_rows[tgt]["type"] == "code":
            try:
                _sync_upstream_context_file(workspace_id, tgt, db)
            except Exception:
                pass
        return {"tool": tool, "edge_id": edge_id, "source_id": src, "target_id": tgt}

    if tool == "update_edge_review":
        edge_id = str(args.get("edge_id") or "").strip()
        label = str(args.get("label") or "relates_to").strip()[:80]
        if not edge_id:
            raise ValueError("edge_id is required for update_edge_review")
        with db.cursor() as cur:
            cur.execute(
                """
                UPDATE edges
                SET label = %s, is_ai_suggested = TRUE, status = 'accepted'
                WHERE id = %s AND workspace_id = %s
                RETURNING id
                """,
                (label, edge_id, workspace_id),
            )
            if cur.fetchone() is None:
                raise ValueError(f"Edge '{edge_id}' not found")
        db.commit()
        return {"tool": tool, "edge_id": edge_id, "label": label}

    if tool == "delete_node":
        node_id = _resolve_ref_id(workspace_id, args.get("node_id"), db, ref_map=ref_map)
        with db.cursor() as cur:
            cur.execute(
                "DELETE FROM nodes WHERE id = %s AND workspace_id = %s",
                (node_id, workspace_id),
            )
        db.commit()
        return {"tool": tool, "deleted_node_id": node_id}

    if tool == "delete_edge":
        edge_id = str(args.get("edge_id") or "").strip()
        with db.cursor() as cur:
            cur.execute(
                "DELETE FROM edges WHERE id = %s AND workspace_id = %s",
                (edge_id, workspace_id),
            )
        db.commit()
        return {"tool": tool, "deleted_edge_id": edge_id}

    if tool == "run_experiment":
        exp_goal = str(args.get("goal") or "").strip()
        if not exp_goal:
            raise ValueError("goal is required for run_experiment")
        exp_res = await run_general_experiment(
            workspace_id,
            exp_goal,
            db,
            llm_config=llm_config,
            verifier_config=verifier_config,
        )
        return {
            "tool": tool,
            "node_id": exp_res.get("result_node_id") or exp_res.get("experiment_node_id"),
            "experiment_node_id": exp_res.get("experiment_node_id"),
            "result_node_id": exp_res.get("result_node_id"),
            "fix_node_id": exp_res.get("fix_node_id"),
            "output": exp_res.get("output"),
        }

    if tool == "build_sandbox":
        paper_node_id = _resolve_ref_id(
            workspace_id,
            args.get("paper_node_id"),
            db,
            ref_map=ref_map,
            require_existing=True,
        )
        if not paper_node_id:
            with db.cursor() as cur:
                cur.execute(
                    "SELECT id FROM nodes WHERE workspace_id = %s AND type = 'paper' ORDER BY created_at DESC LIMIT 1",
                    (workspace_id,),
                )
                row = cur.fetchone()
                if row:
                    paper_node_id = row["id"]
        if not paper_node_id:
            fallback_title = str(args.get("paper_title") or args.get("title") or args.get("goal") or "Research Paper").strip()[:120]
            paper_node_id = uuid.uuid4().hex
            px, py = await get_free_position(workspace_id, 120.0, 120.0, db)
            with db.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO nodes (id, workspace_id, type, title, url, content, metadata_json, tags_json, pos_x, pos_y)
                    VALUES (%s, %s, 'paper', %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        paper_node_id,
                        workspace_id,
                        fallback_title,
                        str(args.get("paper_url") or ""),
                        str(args.get("goal") or ""),
                        json.dumps({"ref": "paper_1"}),
                        json.dumps(["paper"]),
                        px,
                        py,
                    ),
                )
            db.commit()
        auto_res = await run_paper_autopilot(
            workspace_id,
            paper_node_id,
            db,
            llm_config=llm_config,
            verifier_config=verifier_config,
            goal=str(args.get("goal") or goal or ""),
        )
        code_node_id = auto_res.get("code_node_id")
        if code_node_id:
            if ref_map is not None:
                ref_name = str(args.get("ref") or "sandbox_1").strip().lstrip("$")
                ref_map[ref_name] = code_node_id
                ref_map[f"${ref_name}"] = code_node_id
            try:
                _sync_upstream_context_file(workspace_id, code_node_id, db)
            except Exception:
                pass
        ver = (auto_res.get("scaffold") or {}).get("verification") or {}
        verifier_block = {
            "passed": bool(ver.get("passed", ver.get("exit_code") == 0)),
            "summary": str(ver.get("summary") or ""),
            "issues": list(ver.get("issues") or []),
            "fix_instructions": str(ver.get("fix_instructions") or ""),
        }
        return {
            "tool": tool,
            "node_id": code_node_id,
            "code_node_id": code_node_id,
            "result_node_id": auto_res.get("result_node_id"),
            "queued_suggestions": auto_res.get("queued_suggestions", 0),
            "verification": ver or None,
            "verifier": verifier_block,
            "files": (auto_res.get("scaffold") or {}).get("files"),
        }

    if tool == "write_sandbox_file":
        raw_sid = args.get("sandbox_node_id")
        sandbox_node_id = _resolve_ref_id(workspace_id, raw_sid, db, ref_map=ref_map) if raw_sid else None
        rel_path = str(args.get("path") or "").strip()
        content = str(args.get("content") or "")
        if not rel_path:
            raise ValueError("path is required for write_sandbox_file")
        scope_id = project_sandbox.resolve_scope_id(workspace_id, sandbox_node_id)
        written = project_sandbox.write_file(scope_id, rel_path, content)
        _sync_upstream_context_file(workspace_id, sandbox_node_id, db)
        return {
            "tool": tool,
            "sandbox_node_id": sandbox_node_id,
            "files": project_sandbox.list_files(scope_id),
            **written,
        }

    if tool == "install_sandbox_deps":
        raw_sid = args.get("sandbox_node_id")
        sandbox_node_id = _resolve_ref_id(workspace_id, raw_sid, db, ref_map=ref_map) if raw_sid else None
        scope_id = project_sandbox.resolve_scope_id(workspace_id, sandbox_node_id)
        return {"tool": tool, "sandbox_node_id": sandbox_node_id, **project_sandbox.install_requirements(scope_id)}

    if tool == "run_sandbox_script":
        raw_sid = args.get("sandbox_node_id")
        sandbox_node_id = _resolve_ref_id(workspace_id, raw_sid, db, ref_map=ref_map) if raw_sid else None
        entry_file = str(args.get("entry_file") or "main.py").strip() or "main.py"
        scope_id = _sync_upstream_context_file(workspace_id, sandbox_node_id, db)
        run_res = project_sandbox.run_script(scope_id, entry_file=entry_file, timeout=30)

        code_files: dict[str, str] = {}
        for fname in project_sandbox.list_files(scope_id):
            if fname in (META_FILENAME, "upstream_context.json"):
                continue
            try:
                code_files[fname] = project_sandbox.read_file(scope_id, fname)[:4000]
            except Exception:
                continue

        meta_info = load_paper_sandbox_meta(scope_id) or {}
        meta_goal = " — ".join(
            part for part in (meta_info.get("paper_title"), meta_info.get("summary")) if part
        )
        verify_goal = (
            str(args.get("goal") or "").strip()
            or goal.strip()
            or meta_goal
            or f"Run {entry_file} cleanly on CPU without placeholders/stubs and print computed metrics."
        )
        verdict = await verify_code_execution(
            goal=verify_goal,
            files_or_code=code_files,
            run_result={
                "entry_file": entry_file,
                "exit_code": run_res.get("exit_code"),
                "stdout": run_res.get("stdout") or "",
                "stderr": run_res.get("stderr") or "",
            },
            verifier_config=verifier_config,
            primary_config=llm_config,
        )

        if sandbox_node_id:
            with db.cursor() as cur:
                cur.execute(
                    "SELECT metadata_json FROM nodes WHERE id = %s AND workspace_id = %s",
                    (sandbox_node_id, workspace_id),
                )
                row = cur.fetchone()
                if row is not None:
                    meta = _safe_json_loads(row.get("metadata_json"), {})
                    meta["exit_code"] = run_res.get("exit_code")
                    meta["verified"] = verdict["passed"]
                    meta["verifier_summary"] = verdict["summary"]
                    meta["last_stdout"] = (run_res.get("stdout") or "")[-1000:]
                    meta["last_stderr"] = (run_res.get("stderr") or "")[-800:]
                    cur.execute(
                        "UPDATE nodes SET metadata_json = %s WHERE id = %s AND workspace_id = %s",
                        (json.dumps(meta), sandbox_node_id, workspace_id),
                    )
            db.commit()
        return {
            "tool": tool,
            "sandbox_node_id": sandbox_node_id,
            "entry_file": entry_file,
            "exit_code": run_res.get("exit_code"),
            "duration_ms": run_res.get("duration_ms"),
            "stdout": (run_res.get("stdout") or "")[-2500:],
            "stderr": (run_res.get("stderr") or "")[-1500:],
            "verifier": verdict,
        }

    if tool == "verify_sandbox_loop":
        raw_sid = args.get("sandbox_node_id")
        sandbox_node_id = _resolve_ref_id(workspace_id, raw_sid, db, ref_map=ref_map) if raw_sid else None
        if not sandbox_node_id:
            with db.cursor() as cur:
                cur.execute(
                    "SELECT id FROM nodes WHERE workspace_id = %s AND type = 'code' ORDER BY created_at DESC LIMIT 1",
                    (workspace_id,),
                )
                row = cur.fetchone()
                if row:
                    sandbox_node_id = row["id"]
        loop_res = await run_verify_and_fix_loop_on_sandbox(
            workspace_id=workspace_id,
            sandbox_node_id=sandbox_node_id,
            db=db,
            llm_config=llm_config,
            verifier_config=verifier_config,
            max_repairs=int(args.get("max_rounds") or 3),
        )
        ver = loop_res.get("verification") or {}
        return {
            "tool": tool,
            "node_id": sandbox_node_id,
            "sandbox_node_id": sandbox_node_id,
            "result_node_id": loop_res.get("result_node_id"),
            "verification": ver,
            "files": loop_res.get("files"),
        }

    raise ValueError(f"Unhandled tool: {tool}")


async def _run_read_tool(
    workspace_id: str,
    tool_name: str,
    args: dict,
    db,
    ref_map: dict[str, str] | None = None,
) -> dict:
    try:
        if tool_name == "fetch_url":
            return await asyncio.wait_for(fetch_url(str(args.get("url") or "")), timeout=12.0)
        if tool_name == "search_arxiv":
            return {"results": await asyncio.wait_for(search_arxiv(str(args.get("query") or ""), max_results=4), timeout=12.0)}
        if tool_name == "search_huggingface":
            return await asyncio.wait_for(
                search_huggingface(
                    str(args.get("query") or ""),
                    kind=str(args.get("kind") or "all"),
                    max_results=4,
                ),
                timeout=12.0,
            )
        if tool_name == "search_github":
            return {"results": await asyncio.wait_for(search_github(str(args.get("query") or ""), max_results=4), timeout=12.0)}
        if tool_name == "web_search":
            return {"results": await asyncio.wait_for(web_search(str(args.get("query") or ""), max_results=4), timeout=12.0)}
        if tool_name == "get_node_context":
            nid = _resolve_ref_id(workspace_id, args.get("node_id"), db, ref_map=ref_map)
            return _collect_connected_context(workspace_id, nid, db)
        if tool_name == "list_sandbox_files":
            raw_sid = args.get("sandbox_node_id")
            sid = _resolve_ref_id(workspace_id, raw_sid, db, ref_map=ref_map) if raw_sid else None
            scope_id = project_sandbox.resolve_scope_id(workspace_id, sid)
            return {"sandbox_node_id": sid, "files": project_sandbox.list_files(scope_id)}
        if tool_name == "read_sandbox_file":
            raw_sid = args.get("sandbox_node_id")
            sid = _resolve_ref_id(workspace_id, raw_sid, db, ref_map=ref_map) if raw_sid else None
            path = str(args.get("path") or "main.py").strip()
            scope_id = project_sandbox.resolve_scope_id(workspace_id, sid)
            return {"sandbox_node_id": sid, "path": path, "content": project_sandbox.read_file(scope_id, path)[:5000]}
        return {"error": f"Unknown read tool '{tool_name}'"}
    except Exception as exc:
        return {"error": str(exc)}


async def run_agent_harness(
    workspace_id: str,
    goal: str,
    db,
    llm_config: dict | None = None,
    auto_approve: bool = False,
    verifier_config: dict | None = None,
    selected_node_id: str | None = None,
) -> dict:
    """
    Autonomous Antigravity-style ReAct Agent Harness:
    1. Inspects workspace graph + connected upstream/downstream node contexts + sandbox files.
    2. Loops up to 8 steps with real research & sandbox tools:
       - Always executes read/internet/inspection tools (`search_arxiv`, `search_huggingface`,
         `search_github`, `fetch_url`, `web_search`, `get_node_context`, `list_sandbox_files`,
         `read_sandbox_file`).
       - When `auto_approve=True`, executes mutations/sandbox writes/runs immediately, captures
         real exit_code/stdout/stderr/node_ids, fixes errors, verifies, connects downstream nodes
         with `$ref`, and replies with verified observations.
       - When `auto_approve=False`, finishes discovery first and queues `$ref`-connected actions
         chronologically for human review / Approve All.
    """
    cleaned_goal = (goal or "").strip()
    if not cleaned_goal:
        return {"error": "Goal prompt cannot be empty."}

    with db.cursor() as cur:
        cur.execute("UPDATE agents SET status = 'working' WHERE id = 'agent_planner'")
        cur.execute(
            """
            INSERT INTO agent_logs (workspace_id, agent_id, node_id, action, reasoning, approval_status)
            VALUES (%s, 'agent_planner', %s, %s, %s, 'auto')
            """,
            (workspace_id, selected_node_id, "[USER CHAT]", cleaned_goal),
        )
    db.commit()

    tool_observations = []
    proposed_actions = []
    queued_logs = []
    executed = []
    ref_map: dict[str, str] = {}
    final_thought = ""
    final_reply = ""

    system_prompt = """You are the ResearchGraph Autonomous Research Agent (working like an Antigravity IDE + research engineer).
You collaborate with the researcher on an interactive node-graph canvas + multi-file Python sandbox.
You MUST reply ONLY with valid JSON matching this exact schema:
{
  "thought": "Brief 1-sentence internal reasoning",
  "reply": "Clear, helpful 1-4 sentence response summarizing verified findings or proposed changes",
  "read_tools": [
    {"tool": "fetch_url|search_arxiv|search_huggingface|search_github|web_search|get_node_context|list_sandbox_files|read_sandbox_file", "args": {...}}
  ],
  "proposed_actions": [
    {
      "tool": "create_node|update_node|connect_nodes|delete_node|delete_edge|build_sandbox|write_sandbox_file|install_sandbox_deps|run_sandbox_script|verify_sandbox_loop|run_experiment",
      "args": { ... },
      "reason": "Why this action helps the researcher's request"
    }
  ],
  "done": false
}

Tool argument schemas:
- Read/Inspection tools (execute immediately; results appear in TOOL OBSERVATIONS on your next step):
  - fetch_url: {"url": "https://arxiv.org/... or https://github.com/... or https://huggingface.co/..."}
  - search_arxiv: {"query": "search keywords"}
  - search_huggingface: {"query": "keywords", "kind": "all|models|datasets|papers"}
  - search_github: {"query": "search keywords"}
  - web_search: {"query": "search keywords"}
  - get_node_context: {"node_id": "existing node id or $ref"} (returns node details, parameters, upstream inputs, downstream outputs, sandbox files)
  - list_sandbox_files: {"sandbox_node_id": "optional code node id or $ref"}
  - read_sandbox_file: {"path": "main.py", "sandbox_node_id": "optional code node id or $ref"}

- Canvas & Sandbox mutation tools:
  - create_node: {"ref": "optional symbolic id e.g. paper_1", "type": "paper|question|dataset|code|note|experiment|result|error_fix", "title": "...", "url": "...", "content": "...", "parameters": {"optional": "value"}, "tags": ["..."], "connect_to_id": "optional existing id or $paper_1", "edge_label": "cites|uses_dataset|reference_repo|implements|reproduces|relates_to"}
  - update_node: {"node_id": "existing id or $ref", "title": "optional", "url": "optional", "content": "optional", "append_note": "optional note", "parameters": {"optional": "kv"}, "tags": ["optional"]}
  - connect_nodes: {"source_id": "id or $ref", "target_id": "id or $ref", "label": "e.g. cites, uses_dataset, reference_repo, implements, produced"}
  - delete_node: {"node_id": "existing id or $ref"}
  - delete_edge: {"edge_id": "existing edge id"}
  - build_sandbox: {"paper_node_id": "existing paper node id or $paper_1", "ref": "optional symbolic id e.g. sandbox_1", "goal": "optional reproduction focus"}
  - write_sandbox_file: {"path": "e.g. main.py", "content": "full python/text file content", "sandbox_node_id": "optional code node id or $sandbox_1"}
  - install_sandbox_deps: {"sandbox_node_id": "optional code node id or $sandbox_1"}
  - run_sandbox_script: {"entry_file": "main.py", "sandbox_node_id": "optional code node id or $sandbox_1"}
  - verify_sandbox_loop: {"sandbox_node_id": "optional code node id or $sandbox_1", "max_rounds": 3} (triggers Agent 1 Builder <-> Agent 2 Logical Verifier Bot loop to verify results against the paper and iteratively fix code!)
  - run_experiment: {"goal": "concise benchmark or script goal"}

CRITICAL AGENT RULES:
1. When the researcher asks to analyze a paper, find related work/datasets/code, and reproduce it:
   - FIRST use `read_tools` (`search_arxiv`, `search_huggingface`, `search_github`, `fetch_url`) to gather real titles, URLs, abstracts, datasets, and repos before creating nodes!
   - Create the main paper node with `"ref": "paper_1"` if it does not already exist on the canvas, and ALWAYS connect every related paper, Hugging Face dataset/model (`type: "dataset"` or `"code"`), GitHub repo (`type: "code"`), and sandbox node back to `"connect_to_id": "$paper_1"` (or the existing paper's `node_id`) so the graph is properly wired and data flows downstream!
   - Include `"parameters"` when relevant so downstream nodes & sandboxes automatically receive `upstream_context.json`.
   - Call `build_sandbox` with `"paper_node_id": "$paper_1"` (or existing paper `node_id`) and `"ref": "sandbox_1"` to automatically create the code node, write the reproduction repository, and run the two-agent Builder <-> Logical Verifier Bot loop until results pass!
2. When Auto-apply is active (`auto_approve=true` in observations) and you build/edit/run sandbox code:
   - Inspect tool outputs! `build_sandbox` and `verify_sandbox_loop` return `verification.verdict` (`PASS` or `FAIL`), `verification.verifier_reasoning`, `verification.checks`, `verification.dialogue`, and `verification.passed` (`run_sandbox_script` returns `verifier.passed` / `verifier.fix_instructions`).
   - If `verdict == "FAIL"`, `verifier.passed == false`, or `exit_code != 0`, set `"done": false`, use `read_sandbox_file` / `write_sandbox_file` / `verify_sandbox_loop` (or `run_sandbox_script`) to apply fixes, and re-verify until `verdict == "PASS"` (or `verifier.passed == true`) and `exit_code == 0`.
   - Never claim results are faithfully reproduced or verified unless tool observations confirm `exit_code == 0` AND Logical Verifier `verdict == "PASS"` (or `verifier.passed == true`).
   - Once verified, create/update a connected `result` node if needed, report the verified metrics and the Logical Verifier Bot's check summary, then set `"done": true`.
3. Never invent fake existing node IDs; for nodes created in the same batch or earlier steps, reference them using `"$<ref>"`."""

    max_steps = 8 if auto_approve else 5
    try:
        for _step in range(max_steps):
            graph = _snapshot_graph(workspace_id, db)
            obs_block = (
                json.dumps(tool_observations[-12:], indent=2)
                if tool_observations
                else "None yet."
            )
            sel_block = (
                f"CURRENTLY SELECTED NODE ID BY USER: {selected_node_id}\n\n"
                if selected_node_id
                else ""
            )
            ref_block = (
                f"SYMBOLIC REF MAP SO FAR: {json.dumps(ref_map)}\n"
                if ref_map
                else ""
            )
            prompt = (
                f"EXECUTION MODE: {'auto_approve=true (mutations execute immediately and return tool outputs!)' if auto_approve else 'auto_approve=false (read_tools execute immediately; proposed_actions queue for human Approve / Approve All)'}\n"
                f"STEP: {_step + 1}/{max_steps}\n"
                f"RESEARCHER MESSAGE:\n{cleaned_goal}\n\n"
                f"{sel_block}"
                f"{ref_block}"
                f"CURRENT WORKSPACE GRAPH:\n{json.dumps(graph, indent=2)}\n\n"
                f"TOOL OBSERVATIONS SO FAR:\n{obs_block}\n\n"
                f"Return your next JSON response."
            )
            reply = await call_llm_json(
                prompt,
                system_prompt=system_prompt,
                config=llm_config,
            )
            final_thought = str(reply.get("thought") or "").strip()
            final_reply = str(reply.get("reply") or final_thought or "").strip()

            ran_any_tool = False
            ran_read_tool = False
            read_calls = reply.get("read_tools") or []
            if isinstance(read_calls, list) and read_calls:
                for idx_c, call in enumerate(read_calls[:4]):
                    t_name = str(call.get("tool") or "").strip()
                    t_args = call.get("args") or {}
                    if t_name in READ_TOOLS:
                        ran_any_tool = True
                        ran_read_tool = True
                        await ws_manager.broadcast(
                            workspace_id,
                            {
                                "event": "cursor_move",
                                "agent_id": "agent_planner",
                                "agent_name": "Research Assistant",
                                "x": 180.0 + idx_c * 140.0,
                                "y": 140.0,
                                "label": f"Tool: {t_name}",
                            },
                        )
                        res = await _run_read_tool(workspace_id, t_name, t_args, db, ref_map=ref_map)
                        tool_observations.append(
                            {"tool": t_name, "args": t_args, "output": res}
                        )
                        with db.cursor() as cur:
                            cur.execute(
                                """
                                INSERT INTO agent_logs (workspace_id, agent_id, action, reasoning, approval_status)
                                VALUES (%s, 'agent_planner', %s, %s, 'auto')
                                """,
                                (
                                    workspace_id,
                                    f"[TOOL: {t_name}] {json.dumps(t_args)[:120]}",
                                    final_thought or "Gathered external/workspace context.",
                                ),
                            )
                        db.commit()

            actions = reply.get("proposed_actions") or []
            raw_valid_actions = [
                act for act in actions
                if isinstance(act, dict) and str(act.get("tool") or "") in MUTATION_TOOLS
            ] if isinstance(actions, list) else []

            # Universal Gatekeeper Verifier: filter discovered external nodes (GitHub repos, papers, datasets)
            # before executing or proposing so off-topic noise never hits the graph.
            external_create_indices: list[int] = []
            external_candidates: list[dict] = []
            for i_act, act in enumerate(raw_valid_actions):
                if act.get("tool") != "create_node":
                    continue
                cargs = act.get("args") or {}
                ctype = str(cargs.get("type") or "").lower()
                curl = str(cargs.get("url") or "").strip()
                if ctype in ("code", "paper", "dataset") and curl and curl not in cleaned_goal:
                    external_create_indices.append(i_act)
                    external_candidates.append(
                        {
                            "act_idx": i_act,
                            "kind": ctype,
                            "title": cargs.get("title") or "",
                            "url": curl,
                            "description": cargs.get("content") or "",
                        }
                    )

            valid_actions = list(raw_valid_actions)
            if external_candidates:
                try:
                    anchor_title = next(
                        (n.get("title") for n in graph.get("nodes", []) if n.get("type") == "paper"),
                        cleaned_goal[:120],
                    )
                    gk = await verify_candidate_items(
                        context_title=anchor_title or cleaned_goal[:120],
                        goal=cleaned_goal,
                        candidates=external_candidates,
                        llm_config=llm_config,
                        verifier_config=verifier_config,
                        max_per_kind={"code": 4, "paper": 5, "dataset": 3},
                    )
                    accepted_map = {
                        c["act_idx"]: c for c in (gk.get("accepted") or []) if "act_idx" in c
                    }
                    rejected_indices = {
                        c["act_idx"] for c in (gk.get("rejected") or []) if "act_idx" in c
                    }
                    filtered_actions = []
                    for i_act, act in enumerate(raw_valid_actions):
                        if i_act in rejected_indices:
                            continue
                        if i_act in accepted_map:
                            meta_patch = dict((act.get("args") or {}).get("metadata") or {})
                            meta_patch["verified_by"] = "agent_verifier"
                            meta_patch["verified_tier"] = accepted_map[i_act].get("verified_tier", "relevant")
                            meta_patch["verified_confidence"] = accepted_map[i_act].get("verified_confidence", 0.8)
                            meta_patch["verified_reason"] = accepted_map[i_act].get("verified_reason", "")
                            act["args"]["metadata"] = meta_patch
                        filtered_actions.append(act)
                    valid_actions = filtered_actions
                except Exception:
                    valid_actions = raw_valid_actions

            if auto_approve:
                for act in valid_actions:
                    ran_any_tool = True
                    tool_name = str(act.get("tool"))
                    args = act.get("args") or {}
                    reason = str(act.get("reason") or final_thought or "Executed by Research Assistant.")
                    action_label = _format_action_label(tool_name, args)
                    payload = {"tool": tool_name, "args": args}
                    try:
                        res = await execute_harness_action(
                            workspace_id,
                            payload,
                            db,
                            llm_config=llm_config,
                            verifier_config=verifier_config,
                            ref_map=ref_map,
                            goal=cleaned_goal,
                        )
                    except Exception as act_exc:
                        res = {"tool": tool_name, "error": str(act_exc)}
                    executed.append(res)
                    tool_observations.append(
                        {"tool": tool_name, "args": args, "output": res}
                    )
                    with db.cursor() as cur:
                        cur.execute(
                            """
                            INSERT INTO agent_logs (workspace_id, agent_id, node_id, action, reasoning, payload_json, approval_status)
                            VALUES (%s, %s, %s, %s, %s, %s, 'approved')
                            RETURNING id
                            """,
                            (
                                workspace_id,
                                _agent_for_tool(tool_name),
                                res.get("node_id"),
                                action_label,
                                reason,
                                json.dumps(payload),
                            ),
                        )
                        log_id = cur.fetchone()["id"]
                    db.commit()
                    queued_logs.append({"id": log_id, "status": "approved", "action": action_label})

                if reply.get("done") or not ran_any_tool:
                    break
            else:
                if valid_actions:
                    proposed_actions.extend(valid_actions)
                if reply.get("done") or (not ran_read_tool and (proposed_actions or not ran_any_tool)):
                    break

        if not auto_approve:
            for act in proposed_actions:
                tool_name = str(act.get("tool"))
                args = act.get("args") or {}
                reason = str(act.get("reason") or final_thought or "Proposed by Research Assistant.")
                action_label = _format_action_label(tool_name, args)
                payload = {"tool": tool_name, "args": args}
                with db.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO agent_logs (workspace_id, agent_id, action, reasoning, payload_json, approval_status)
                        VALUES (%s, %s, %s, %s, %s, 'pending')
                        RETURNING id
                        """,
                        (
                            workspace_id,
                            _agent_for_tool(tool_name),
                            action_label,
                            reason,
                            json.dumps(payload),
                        ),
                    )
                    log_id = cur.fetchone()["id"]
                db.commit()
                queued_logs.append({"id": log_id, "status": "pending", "action": action_label})

        if not queued_logs and final_reply:
            with db.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO agent_logs (workspace_id, agent_id, node_id, action, reasoning, approval_status)
                    VALUES (%s, 'agent_planner', %s, '[AI CHAT]', %s, 'auto')
                    """,
                    (workspace_id, selected_node_id, final_reply),
                )
            db.commit()
        elif auto_approve and final_reply:
            with db.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO agent_logs (workspace_id, agent_id, node_id, action, reasoning, approval_status)
                    VALUES (%s, 'agent_planner', %s, '[AI CHAT]', %s, 'auto')
                    """,
                    (workspace_id, selected_node_id, final_reply),
                )
            db.commit()

        with db.cursor() as cur:
            cur.execute(
                """
                UPDATE agents
                SET status = %s, tasks_completed = tasks_completed + 1
                WHERE id = 'agent_planner'
                """,
                ("waiting_approval" if (queued_logs and not auto_approve) else "idle",),
            )
        db.commit()

        await ws_manager.broadcast(
            workspace_id,
            {
                "event": "graph_updated",
                "workspace_id": workspace_id,
                "agent_id": "agent_planner",
            },
        )

        return {
            "status": "completed",
            "thought": final_thought,
            "reply": final_reply,
            "internet_calls": len(tool_observations),
            "proposed_count": len(queued_logs),
            "executed": executed,
            "logs": queued_logs,
        }
    except Exception as exc:
        with db.cursor() as cur:
            cur.execute("UPDATE agents SET status = 'idle' WHERE id = 'agent_planner'")
        db.commit()
        return {"error": str(exc)}
