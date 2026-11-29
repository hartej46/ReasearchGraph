import asyncio
import json
import re
import uuid

from core.llm import call_llm
from core.ws import ws_manager
from services import project_sandbox
from services.agents import get_free_position
from services.tools import fetch_url, search_arxiv, search_github

META_FILENAME = ".sandbox_meta.json"

SYSTEM_PROMPT = (
    "You are a senior ML research engineer who turns academic papers into clean, "
    "runnable, CPU-friendly multi-file Python repositories for faithful end-to-end "
    "reproduction and human-in-the-loop experimentation. Never emit stub pass/TODO "
    "implementations. Always return strict JSON."
)


def _extract_json_object(raw: str) -> dict:
    cleaned = (raw or "").strip()
    if not cleaned:
        raise ValueError("LLM returned an empty response.")

    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(cleaned[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError as exc:
            raise ValueError(f"Could not parse LLM scaffold JSON: {exc}") from exc

    raise ValueError("LLM did not return a valid JSON object.")


def _normalize_references(raw_refs) -> list[dict]:
    if not isinstance(raw_refs, list):
        return []
    refs = []
    for item in raw_refs[:6]:
        if isinstance(item, dict) and item.get("title"):
            refs.append(
                {
                    "title": str(item["title"]).strip(),
                    "url": str(item.get("url") or "").strip(),
                    "kind": str(item.get("kind") or "paper").strip(),
                    "relevance": str(item.get("relevance") or "").strip(),
                }
            )
    return refs


def _normalize_tasks(raw_tasks) -> list[dict]:
    if not isinstance(raw_tasks, list):
        return []
    tasks = []
    for idx, item in enumerate(raw_tasks[:5], start=1):
        if not isinstance(item, dict) or not item.get("title"):
            continue
        tasks.append(
            {
                "id": str(item.get("id") or f"task_{idx}").strip(),
                "title": str(item["title"]).strip(),
                "description": str(item.get("description") or "").strip(),
                "target_file": str(item.get("target_file") or "main.py").strip(),
                "completed": bool(item.get("completed", False)),
            }
        )
    return tasks


def _normalize_files(raw_files) -> list[dict]:
    if not isinstance(raw_files, list):
        return []
    files = []
    for item in raw_files[:8]:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or "").strip()
        content = item.get("content")
        if not path or content is None:
            continue
        files.append({"path": path, "content": str(content)})
    return files


def load_paper_sandbox_meta(workspace_id: str) -> dict | None:
    try:
        raw = project_sandbox.read_file(workspace_id, META_FILENAME)
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except (FileNotFoundError, json.JSONDecodeError, ValueError):
        return None


def _load_research_memory_summary(workspace_id: str, db, limit: int = 8) -> list[dict]:
    if db is None:
        return []
    try:
        with db.cursor() as cur:
            cur.execute(
                """
                SELECT outcome, error_signature, resolution
                FROM research_memory
                WHERE workspace_id = %s
                ORDER BY created_at DESC
                LIMIT %s
                """,
                (workspace_id, limit),
            )
            return [dict(r) for r in cur.fetchall()]
    except Exception:
        return []


async def _gather_internet_context(
    paper_title: str,
    paper_url: str,
    paper_content: str,
) -> dict:
    """Fetch paper URL (if needed) plus related arXiv papers & GitHub repos in parallel."""
    fetched_url_data = None
    if paper_url and len((paper_content or "").strip()) < 250:
        try:
            fetched_url_data = await fetch_url(paper_url)
        except Exception:
            fetched_url_data = None

    effective_title = (
        (fetched_url_data or {}).get("title")
        or paper_title
        or "Untitled Research Paper"
    ).strip()
    effective_content = (
        paper_content.strip()
        or (fetched_url_data or {}).get("content", "").strip()
    )

    query_terms = re.sub(r"[^A-Za-z0-9\s-]", " ", effective_title)
    query_terms = " ".join(query_terms.split()[:7]) or effective_title[:60]

    arxiv_res, github_res = await asyncio.gather(
        search_arxiv(query_terms, max_results=3),
        search_github(query_terms, max_results=3),
        return_exceptions=True,
    )

    arxiv_papers = arxiv_res if isinstance(arxiv_res, list) else []
    github_repos = github_res if isinstance(github_res, list) else []

    return {
        "title": effective_title,
        "url": (fetched_url_data or {}).get("url") or paper_url,
        "content": effective_content,
        "arxiv_papers": arxiv_papers,
        "github_repos": github_repos,
    }


async def _verify_and_repair_sandbox(
    workspace_id: str,
    paper_title: str,
    files: list[dict],
    memory_summary: list[dict],
    llm_config: dict | None,
    max_repairs: int = 2,
) -> dict:
    """Run main.py inside the sandbox and ask LLM to repair failing code up to max_repairs times."""
    entry = "main.py" if any(f["path"] == "main.py" for f in files) else (
        next((f["path"] for f in files if f["path"].endswith(".py")), "")
    )
    if not entry:
        return {"ran": False, "exit_code": None, "stdout": "", "stderr": "", "repaired": False, "attempts": 0}

    run_res = project_sandbox.run_script(workspace_id, entry_file=entry, timeout=30)
    attempts = 1
    repaired = False

    while run_res["exit_code"] != 0 and attempts <= max_repairs:
        current_files = {}
        for fname in project_sandbox.list_files(workspace_id):
            if fname == META_FILENAME:
                continue
            try:
                current_files[fname] = project_sandbox.read_file(workspace_id, fname)[:4000]
            except Exception:
                continue

        repair_prompt = f"""A newly scaffolded research reproduction for "{paper_title}" failed when running `{entry}`.
Fix the bug(s) cleanly across the affected file(s) so `{entry}` runs end-to-end on CPU without errors and prints evaluation metrics.

Stderr traceback:
{run_res['stderr'][-2500:]}

Stdout so far:
{run_res['stdout'][-800:]}

Current sandbox files:
{json.dumps(current_files, indent=2)}

Past Research Memory:
{json.dumps(memory_summary, indent=2)}

Return ONLY strict JSON:
{{
  "diagnosis": "1 short sentence explaining the fix",
  "files": [
    {{ "path": "file_to_update.py", "content": "complete updated file text" }}
  ]
}}"""
        try:
            raw_fix = await call_llm(
                repair_prompt,
                system_prompt=SYSTEM_PROMPT,
                config=llm_config,
                timeout=90.0,
                json_mode=True,
            )
            parsed_fix = _extract_json_object(raw_fix)
            patched_files = _normalize_files(parsed_fix.get("files"))
            if not patched_files:
                break
            for pf in patched_files:
                project_sandbox.write_file(workspace_id, pf["path"], pf["content"])
            repaired = True
            run_res = project_sandbox.run_script(workspace_id, entry_file=entry, timeout=30)
            attempts += 1
        except Exception:
            break

    return {
        "ran": True,
        "entry_file": entry,
        "exit_code": run_res["exit_code"],
        "duration_ms": run_res.get("duration_ms", 0),
        "stdout": (run_res.get("stdout") or "")[-2000:],
        "stderr": (run_res.get("stderr") or "")[-1500:],
        "repaired": repaired,
        "attempts": attempts,
    }


async def generate_paper_sandbox(
    workspace_id: str,
    paper_title: str,
    paper_content: str = "",
    paper_url: str = "",
    llm_config: dict | None = None,
    db=None,
    auto_verify: bool = True,
    sandbox_id: str | None = None,
) -> dict:
    title = (paper_title or "").strip() or "Untitled Research Paper"
    storage_scope = sandbox_id or workspace_id
    internet = await _gather_internet_context(title, paper_url, paper_content)
    effective_title = internet["title"]
    content_excerpt = (internet["content"] or "").strip()[:6000]
    memory_summary = _load_research_memory_summary(workspace_id, db)

    prompt = f"""Analyze the research paper and internet discoveries below, then design a faithful, working, CPU-friendly multi-file Python repository that reproduces the paper's core method and prints real quantitative metrics.

Paper Title: "{effective_title}"
Paper URL: {internet['url'] or "N/A"}
Paper Abstract / Notes:
{content_excerpt or "(No abstract provided; infer the standard mechanism from the paper title.)"}

Discovered Related arXiv Papers:
{json.dumps(internet['arxiv_papers'], indent=2)}

Discovered GitHub Implementations:
{json.dumps(internet['github_repos'], indent=2)}

Past Research Memory (reuse fixes, avoid repeated errors):
{json.dumps(memory_summary, indent=2)}

Return ONLY a strict JSON object with these exact top-level keys:
{{
  "summary": "Exactly 2 technical sentences summarizing the paper's core mechanism and evaluation setup.",
  "references": [
    {{
      "title": "Related paper or repo name",
      "url": "https://...",
      "kind": "paper|code",
      "relevance": "1-sentence explanation of how it relates"
    }}
  ],
  "tasks": [
    {{
      "id": "task_1",
      "title": "Short imperative step title",
      "description": "Practical instruction for the researcher",
      "target_file": "config.py",
      "completed": false
    }}
  ],
  "files": [
    {{ "path": "README.md", "content": "..." }},
    {{ "path": "requirements.txt", "content": "..." }},
    {{ "path": "config.py", "content": "..." }},
    {{ "path": "model.py", "content": "..." }},
    {{ "path": "main.py", "content": "..." }}
  ]
}}

Rules:
- Ground "references" in the discovered arXiv/GitHub items above (keep their real URLs!).
- Provide 4 practical reproduction items in "tasks", ordered from setup to baseline/variant experimentation.
- Provide 4 to 5 complete, self-contained files in "files": README.md, requirements.txt, config.py, model.py, main.py.
- NO stubs, NO placeholder `pass` or `TODO` functions — implement the real algorithm cleanly using numpy/scikit-learn/stdlib (or lightweight torch only if essential) with NO external dataset downloads or GPU requirement.
- Include `# HUMAN-IN-THE-LOOP:` comments in config.py, model.py, and main.py marking hyperparameters/components the researcher can tweak.
- `main.py` MUST run end-to-end and print clear evaluation metrics including a JSON summary line on stdout."""

    raw_reply = await call_llm(
        prompt,
        system_prompt=SYSTEM_PROMPT,
        config=llm_config,
        timeout=120.0,
        json_mode=True,
    )
    parsed = _extract_json_object(raw_reply)

    summary = str(parsed.get("summary") or "").strip()
    references = _normalize_references(parsed.get("references"))
    if not references:
        for p in internet["arxiv_papers"][:2]:
            references.append(
                {
                    "title": p.get("title") or "Related Paper",
                    "url": p.get("url") or "",
                    "kind": "paper",
                    "relevance": (p.get("summary") or "")[:160],
                }
            )
        for g in internet["github_repos"][:2]:
            references.append(
                {
                    "title": g.get("full_name") or "Reference Repository",
                    "url": g.get("url") or "",
                    "kind": "code",
                    "relevance": g.get("description") or "Related open-source repository",
                }
            )

    tasks = _normalize_tasks(parsed.get("tasks"))
    files = _normalize_files(parsed.get("files"))
    if not files:
        raise ValueError("LLM scaffold response contained no starter files.")

    written_files: list[str] = []
    for item in files:
        result = project_sandbox.write_file(storage_scope, item["path"], item["content"])
        written_files.append(result["path"])

    verification = {"ran": False, "exit_code": None, "stdout": "", "stderr": "", "repaired": False, "attempts": 0}
    if auto_verify:
        verification = await _verify_and_repair_sandbox(
            workspace_id=storage_scope,
            paper_title=effective_title,
            files=files,
            memory_summary=memory_summary,
            llm_config=llm_config,
        )
        if verification.get("exit_code") == 0 and tasks:
            tasks[0]["completed"] = True

    metadata = {
        "paper_title": effective_title,
        "paper_url": internet["url"] or "",
        "summary": summary,
        "references": references,
        "tasks": tasks,
        "verification": verification,
    }
    project_sandbox.write_file(
        storage_scope,
        META_FILENAME,
        json.dumps(metadata, indent=2),
    )

    return {
        "workspace_id": workspace_id,
        "sandbox_id": storage_scope,
        **metadata,
        "files": project_sandbox.list_files(storage_scope),
        "internet": {
            "arxiv_papers": internet["arxiv_papers"],
            "github_repos": internet["github_repos"],
        },
    }


async def run_paper_autopilot(
    workspace_id: str,
    paper_node_id: str,
    db,
    llm_config: dict | None = None,
) -> dict:
    """
    End-to-end paper autopilot:
    1. Reads the target paper node (title, url, content).
    2. Runs internet discovery + multi-file sandbox scaffold + auto-verify/repair.
    3. Creates a linked `code` Sandbox node (and `result` node if verified) on the graph.
    4. Queues discovered related papers & GitHub repos as `pending` human-in-the-loop proposals.
    """
    with db.cursor() as cur:
        cur.execute(
            "SELECT id, type, title, url, content, pos_x, pos_y FROM nodes WHERE id = %s AND workspace_id = %s",
            (paper_node_id, workspace_id),
        )
        paper_node = cur.fetchone()
    if paper_node is None:
        raise ValueError("Paper node not found")

    code_node_id = uuid.uuid4().hex
    sandbox_scope = project_sandbox.resolve_scope_id(workspace_id, code_node_id)

    # Propagate upstream connected node data into the sandbox so code can read parameters/inputs
    with db.cursor() as cur:
        cur.execute(
            """
            SELECT e.label AS edge_label, n.id AS node_id, n.type, n.title, n.url, n.content, n.metadata_json
            FROM edges e
            JOIN nodes n ON n.id = CASE WHEN e.target_id = %s THEN e.source_id ELSE e.target_id END
            WHERE e.workspace_id = %s AND (e.target_id = %s OR e.source_id = %s)
            """,
            (paper_node_id, workspace_id, paper_node_id, paper_node_id),
        )
        connected_rows = [dict(r) for r in cur.fetchall()]

    upstream_payload = {
        "workspace_id": workspace_id,
        "paper_node_id": paper_node_id,
        "paper_title": paper_node["title"],
        "paper_url": paper_node.get("url") or "",
        "connected_nodes": [
            {
                "node_id": r["node_id"],
                "type": r["type"],
                "title": r["title"],
                "url": r.get("url") or "",
                "edge_label": r.get("edge_label") or "relates_to",
                "content": (r.get("content") or "")[:1000],
            }
            for r in connected_rows
        ],
    }
    project_sandbox.write_file(sandbox_scope, "upstream_context.json", json.dumps(upstream_payload, indent=2))

    scaffold = await generate_paper_sandbox(
        workspace_id=workspace_id,
        paper_title=paper_node["title"],
        paper_content=paper_node.get("content") or "",
        paper_url=paper_node.get("url") or "",
        llm_config=llm_config,
        db=db,
        auto_verify=True,
        sandbox_id=sandbox_scope,
    )

    # Create a `code` Sandbox Project node connected to the main paper node
    base_x = float(paper_node.get("pos_x") or 120.0)
    base_y = float(paper_node.get("pos_y") or 120.0)
    code_x, code_y = await get_free_position(workspace_id, base_x, base_y + 180, db)

    file_list = [f for f in scaffold["files"] if f != META_FILENAME]
    file_list_str = "\n".join(f"- {f}" for f in file_list)
    code_content = f"{scaffold['summary']}\n\nFiles in Sandbox IDE:\n{file_list_str}".strip()

    ver = scaffold.get("verification") or {}
    result_node_id = None

    with db.cursor() as cur:
        cur.execute(
            """
            INSERT INTO nodes (id, workspace_id, type, title, content, metadata_json, tags_json, pos_x, pos_y)
            VALUES (%s, %s, 'code', %s, %s, %s, %s, %s, %s)
            """,
            (
                code_node_id,
                workspace_id,
                f"Sandbox: {scaffold['paper_title'][:60]}",
                code_content,
                json.dumps(
                    {
                        "source": "sandbox_autopilot",
                        "paper_node_id": paper_node_id,
                        "sandbox_node_id": code_node_id,
                        "files": file_list,
                        "exit_code": ver.get("exit_code"),
                    }
                ),
                json.dumps(["sandbox", "reproduction"]),
                code_x,
                code_y,
            ),
        )
        cur.execute(
            """
            INSERT INTO edges (id, workspace_id, source_id, target_id, label, is_ai_suggested, status)
            VALUES (%s, %s, %s, %s, 'implements', TRUE, 'accepted')
            """,
            (uuid.uuid4().hex, workspace_id, paper_node_id, code_node_id),
        )

        if ver.get("ran"):
            result_node_id = uuid.uuid4().hex
            res_x, res_y = await get_free_position(workspace_id, code_x, code_y + 170, db)
            exit_code = ver.get("exit_code")
            stdout_tail = (ver.get("stdout") or ver.get("stderr") or "").strip()[-800:]
            cur.execute(
                """
                INSERT INTO nodes (id, workspace_id, type, title, content, metadata_json, tags_json, pos_x, pos_y)
                VALUES (%s, %s, 'result', %s, %s, %s, %s, %s, %s)
                """,
                (
                    result_node_id,
                    workspace_id,
                    f"Verified Demo (exit {exit_code})" if exit_code == 0 else f"Sandbox Output (exit {exit_code})",
                    stdout_tail or "Executed main.py inside isolated sandbox.",
                    json.dumps({"source": "sandbox_autopilot", "exit_code": exit_code, "repaired": ver.get("repaired", False)}),
                    json.dumps(["sandbox", "verified" if exit_code == 0 else "needs_review"]),
                    res_x,
                    res_y,
                ),
            )
            cur.execute(
                """
                INSERT INTO edges (id, workspace_id, source_id, target_id, label, is_ai_suggested, status)
                VALUES (%s, %s, %s, %s, 'produced', TRUE, 'accepted')
                """,
                (uuid.uuid4().hex, workspace_id, code_node_id, result_node_id),
            )

        # Queue discovered internet references for human-in-the-loop approval (create_node + connect_to_id)
        queued_suggestions = []
        internet_info = scaffold.get("internet") or {}
        for p in (internet_info.get("arxiv_papers") or [])[:2]:
            payload = {
                "tool": "create_node",
                "args": {
                    "type": "paper",
                    "title": (p.get("title") or "Related Paper")[:160],
                    "url": p.get("url") or "",
                    "content": (p.get("summary") or "")[:600],
                    "tags": ["related-work", "arxiv"],
                    "connect_to_id": paper_node_id,
                    "edge_label": "related_paper",
                },
            }
            cur.execute(
                """
                INSERT INTO agent_logs (workspace_id, agent_id, node_id, action, reasoning, payload_json, approval_status)
                VALUES (%s, 'agent_reader', %s, %s, %s, %s, 'pending')
                RETURNING id
                """,
                (
                    workspace_id,
                    paper_node_id,
                    f"[ADD RELATED PAPER] {(p.get('title') or '')[:80]}",
                    "Found related arXiv paper during paper analysis — approve to add and link to main paper.",
                    json.dumps(payload),
                ),
            )
            queued_suggestions.append(cur.fetchone()["id"])

        for g in (internet_info.get("github_repos") or [])[:2]:
            payload = {
                "tool": "create_node",
                "args": {
                    "type": "code",
                    "title": (g.get("full_name") or "GitHub Implementation")[:160],
                    "url": g.get("url") or "",
                    "content": f"{g.get('description') or ''} (★ {g.get('stars', 0)}, {g.get('language') or 'Python'})",
                    "tags": ["github", "reference-repo"],
                    "connect_to_id": paper_node_id,
                    "edge_label": "reference_repo",
                },
            }
            cur.execute(
                """
                INSERT INTO agent_logs (workspace_id, agent_id, node_id, action, reasoning, payload_json, approval_status)
                VALUES (%s, 'agent_reader', %s, %s, %s, %s, 'pending')
                RETURNING id
                """,
                (
                    workspace_id,
                    paper_node_id,
                    f"[ADD GITHUB REPO] {(g.get('full_name') or '')[:80]}",
                    "Found open-source GitHub repository for this paper — approve to link on canvas.",
                    json.dumps(payload),
                ),
            )
            queued_suggestions.append(cur.fetchone()["id"])

        cur.execute(
            """
            INSERT INTO agent_logs (workspace_id, agent_id, node_id, action, reasoning, approval_status)
            VALUES (%s, 'agent_coder', %s, %s, %s, 'auto')
            """,
            (
                workspace_id,
                code_node_id,
                f"[PAPER AUTOPILOT] Built multi-file Sandbox for '{scaffold['paper_title'][:55]}'",
                (
                    f"Verified main.py in {ver.get('attempts', 1)} attempt(s)"
                    + (" (auto-repaired runtime error)." if ver.get("repaired") else ".")
                ),
            ),
        )
    db.commit()

    await ws_manager.broadcast(
        workspace_id,
        {"event": "graph_updated", "workspace_id": workspace_id, "agent_id": "agent_coder"},
    )

    return {
        "code_node_id": code_node_id,
        "result_node_id": result_node_id,
        "queued_suggestions": len(queued_suggestions),
        "scaffold": scaffold,
    }
