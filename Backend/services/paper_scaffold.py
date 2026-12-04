import asyncio
import json
import re
import uuid

from core.llm import call_llm, verify_code_execution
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

    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", cleaned, flags=re.IGNORECASE).strip()

    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", cleaned, flags=re.IGNORECASE)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    candidate = cleaned[start : end + 1] if (start != -1 and end > start) else cleaned

    last_err = None
    for attempt in (candidate, re.sub(r",(\s*[}\]])", r"\1", candidate)):
        try:
            parsed = json.loads(attempt, strict=False)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError as exc:
            last_err = exc

    if last_err is not None:
        raise ValueError(f"Could not parse LLM scaffold JSON: {last_err}") from last_err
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


def _read_sandbox_code_map(sandbox_scope: str) -> dict[str, str]:
    current_files: dict[str, str] = {}
    for fname in project_sandbox.list_files(sandbox_scope):
        if fname in (META_FILENAME, "upstream_context.json"):
            continue
        try:
            current_files[fname] = project_sandbox.read_file(sandbox_scope, fname)[:4000]
        except Exception:
            continue
    return current_files


async def _emit_verify_status(
    *,
    workspace_id: str | None,
    db,
    label: str,
    log_action: str | None = None,
    log_reasoning: str = "",
) -> None:
    if workspace_id:
        await ws_manager.broadcast(
            workspace_id,
            {
                "event": "cursor_move",
                "agent_id": "agent_debugger",
                "agent_name": "Verifier Agent",
                "x": 260.0,
                "y": 200.0,
                "label": label,
            },
        )
    if db is not None and workspace_id and log_action:
        try:
            with db.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO agent_logs (workspace_id, agent_id, action, reasoning, approval_status)
                    VALUES (%s, 'agent_debugger', %s, %s, 'auto')
                    """,
                    (workspace_id, log_action[:200], log_reasoning[:1000]),
                )
            db.commit()
        except Exception:
            try:
                db.rollback()
            except Exception:
                pass
        await ws_manager.broadcast(
            workspace_id,
            {"event": "graph_updated", "workspace_id": workspace_id, "agent_id": "agent_debugger"},
        )


async def _verify_and_repair_sandbox(
    sandbox_scope: str,
    paper_title: str,
    files: list[dict],
    memory_summary: list[dict],
    llm_config: dict | None,
    *,
    goal: str = "",
    verifier_config: dict | None = None,
    db=None,
    workspace_id: str | None = None,
    max_repairs: int = 3,
) -> dict:
    """Run main.py, verify correctness via call_verifier(), and rewrite up to max_repairs iterations."""
    entry = "main.py" if any(f["path"] == "main.py" for f in files) else (
        next((f["path"] for f in files if f["path"].endswith(".py")), "")
    )
    if not entry:
        return {
            "ran": False,
            "exit_code": None,
            "stdout": "",
            "stderr": "",
            "repaired": False,
            "attempts": 0,
            "passed": False,
            "summary": "No Python entry file found to verify.",
            "issues": ["No Python entry file found."],
            "iterations": 0,
        }

    max_iterations = max(1, min(int(max_repairs or 3), 3))
    effective_goal = (goal or "").strip() or (
        f"Reproduce '{paper_title}' faithfully on CPU without placeholders/stubs and print computed metrics."
    )
    repaired = False
    iterations = 0
    run_res: dict = {"exit_code": -1, "stdout": "", "stderr": "", "duration_ms": 0}
    verdict: dict = {"passed": False, "summary": "", "issues": [], "fix_instructions": ""}

    for iteration in range(1, max_iterations + 1):
        iterations = iteration
        run_res = project_sandbox.run_script(sandbox_scope, entry_file=entry, timeout=30)

        await _emit_verify_status(
            workspace_id=workspace_id,
            db=db,
            label=f"Iteration {iteration}/{max_iterations}: Verifying...",
        )

        current_files = _read_sandbox_code_map(sandbox_scope)
        verdict = await verify_code_execution(
            goal=effective_goal,
            files_or_code=current_files,
            run_result={
                "entry_file": entry,
                "exit_code": run_res.get("exit_code"),
                "stdout": run_res.get("stdout") or "",
                "stderr": run_res.get("stderr") or "",
            },
            verifier_config=verifier_config,
            primary_config=llm_config,
        )

        if verdict["passed"]:
            await _emit_verify_status(
                workspace_id=workspace_id,
                db=db,
                label=f"Iteration {iteration}/{max_iterations}: Passed",
                log_action=f"[VERIFY {iteration}/{max_iterations}] Passed — {paper_title[:55]}",
                log_reasoning=verdict["summary"],
            )
            break

        will_rewrite = iteration < max_iterations
        state_text = "Failed (re-writing)" if will_rewrite else "Failed (max iterations)"
        await _emit_verify_status(
            workspace_id=workspace_id,
            db=db,
            label=f"Iteration {iteration}/{max_iterations}: {state_text}",
            log_action=f"[VERIFY {iteration}/{max_iterations}] {state_text}",
            log_reasoning=f"{verdict['summary']} {'; '.join(verdict['issues'][:2])}".strip(),
        )

        if not will_rewrite:
            break

        repair_prompt = f"""A research reproduction for "{paper_title}" failed verification (Iteration {iteration}/{max_iterations}).
Goal: {effective_goal}

Verifier Summary: {verdict['summary']}
Verifier Issues:
{json.dumps(verdict['issues'], indent=2)}

Fix Instructions for Coder:
{verdict['fix_instructions']}

Exit Code: {run_res.get('exit_code')}
Stderr traceback:
{(run_res.get('stderr') or '')[-2500:]}

Stdout so far:
{(run_res.get('stdout') or '')[-1000:]}

Current sandbox files:
{json.dumps(current_files, indent=2)}

Past Research Memory:
{json.dumps(memory_summary, indent=2)}

Return ONLY strict JSON patching the affected file(s) so `{entry}` runs end-to-end on CPU, avoids stubs/placeholders, computes real metrics, and satisfies all verifier feedback:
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
                project_sandbox.write_file(sandbox_scope, pf["path"], pf["content"])
            repaired = True
        except Exception:
            break

    return {
        "ran": True,
        "entry_file": entry,
        "exit_code": run_res.get("exit_code"),
        "duration_ms": run_res.get("duration_ms", 0),
        "stdout": (run_res.get("stdout") or "")[-2000:],
        "stderr": (run_res.get("stderr") or "")[-1500:],
        "repaired": repaired,
        "attempts": iterations,
        "passed": bool(verdict.get("passed")),
        "summary": str(verdict.get("summary") or ""),
        "issues": list(verdict.get("issues") or []),
        "fix_instructions": str(verdict.get("fix_instructions") or ""),
        "iterations": iterations,
    }


def _build_fallback_scaffold(
    paper_title: str,
    paper_url: str,
    content_excerpt: str,
    references: list[dict],
) -> dict:
    """Return a clean, runnable CPU starter project when LLM JSON cannot be parsed."""
    safe_title = paper_title.replace('"', '\\"')
    title_literal = json.dumps(paper_title[:80])
    excerpt_line = (content_excerpt or "Starter reproduction sandbox.").splitlines()[0][:240]
    readme = (
        f"# {paper_title}\n\n"
        f"{f'Source: {paper_url}\n\n' if paper_url else ''}"
        f"{excerpt_line}\n\n"
        "## Quick Start\n\n"
        "```bash\n"
        "pip install -r requirements.txt\n"
        "python main.py\n"
        "```\n"
    )
    main_py = (
        f'"""Starter CPU sandbox for: {safe_title}"""\n'
        "import json\n"
        "import numpy as np\n"
        "from sklearn.datasets import make_classification\n"
        "from sklearn.linear_model import LogisticRegression\n"
        "from sklearn.metrics import accuracy_score, f1_score, roc_auc_score\n"
        "from sklearn.model_selection import train_test_split\n\n"
        "# HUMAN-IN-THE-LOOP: adjust dataset & model hyperparameters\n"
        "N_SAMPLES = 500\n"
        "N_FEATURES = 16\n"
        "TEST_SIZE = 0.25\n"
        "C_REG = 1.0\n"
        "RANDOM_SEED = 42\n\n"
        "def run_experiment():\n"
        "    X, y = make_classification(\n"
        "        n_samples=N_SAMPLES,\n"
        "        n_features=N_FEATURES,\n"
        "        n_informative=10,\n"
        "        random_state=RANDOM_SEED,\n"
        "    )\n"
        "    X_train, X_test, y_train, y_test = train_test_split(\n"
        "        X, y, test_size=TEST_SIZE, stratify=y, random_state=RANDOM_SEED\n"
        "    )\n"
        "    clf = LogisticRegression(C=C_REG, max_iter=500, random_state=RANDOM_SEED)\n"
        "    clf.fit(X_train, y_train)\n"
        "    preds = clf.predict(X_test)\n"
        "    probs = clf.predict_proba(X_test)[:, 1]\n"
        "    metrics = {\n"
        f'        "paper": {title_literal},\n'
        '        "accuracy": round(float(accuracy_score(y_test, preds)), 4),\n'
        '        "f1": round(float(f1_score(y_test, preds)), 4),\n'
        '        "roc_auc": round(float(roc_auc_score(y_test, probs)), 4),\n'
        "    }\n"
        "    print(json.dumps(metrics))\n\n"
        'if __name__ == "__main__":\n'
        "    run_experiment()\n"
    )
    return {
        "summary": (
            f"Runnable CPU starter scaffold for '{paper_title}'. "
            "Includes a self-contained baseline pipeline ready for iterative AI tweaks."
        ),
        "references": references,
        "tasks": [
            {
                "id": "task_1",
                "title": "Verify starter execution",
                "description": "Run main.py to establish baseline metrics in the sandbox.",
                "target_file": "main.py",
                "completed": False,
            },
            {
                "id": "task_2",
                "title": "Check dependencies",
                "description": "Inspect requirements.txt and add paper-specific packages if needed.",
                "target_file": "requirements.txt",
                "completed": False,
            },
            {
                "id": "task_3",
                "title": "Implement paper-specific model components",
                "description": "Use the AI Code Assistant to adapt main.py with the paper's architecture.",
                "target_file": "main.py",
                "completed": False,
            },
            {
                "id": "task_4",
                "title": "Log updated metrics to graph",
                "description": "Re-run main.py and click Log Result to Graph to save metrics.",
                "target_file": "main.py",
                "completed": False,
            },
        ],
        "files": [
            {"path": "README.md", "content": readme},
            {"path": "requirements.txt", "content": "numpy>=1.26.0\nscikit-learn>=1.5.0\n"},
            {"path": "main.py", "content": main_py},
        ],
    }


def _default_references_from_internet(internet: dict) -> list[dict]:
    refs: list[dict] = []
    for p in (internet.get("arxiv_papers") or [])[:2]:
        refs.append(
            {
                "title": p.get("title") or "Related Paper",
                "url": p.get("url") or "",
                "kind": "paper",
                "relevance": (p.get("summary") or "")[:160],
            }
        )
    for g in (internet.get("github_repos") or [])[:2]:
        refs.append(
            {
                "title": g.get("full_name") or g.get("name") or "Reference Repository",
                "url": g.get("url") or "",
                "kind": "code",
                "relevance": g.get("description") or "Related open-source repository",
            }
        )
    return refs


async def generate_paper_sandbox(
    workspace_id: str,
    paper_title: str,
    paper_content: str = "",
    paper_url: str = "",
    llm_config: dict | None = None,
    db=None,
    auto_verify: bool = True,
    sandbox_id: str | None = None,
    verifier_config: dict | None = None,
    paper_goal: str = "",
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

    parsed = None
    parse_err = None
    raw_reply = await call_llm(
        prompt,
        system_prompt=SYSTEM_PROMPT,
        config=llm_config,
        timeout=120.0,
        json_mode=True,
    )
    try:
        candidate = _extract_json_object(raw_reply)
        if _normalize_files(candidate.get("files")):
            parsed = candidate
        else:
            parse_err = ValueError("LLM scaffold response contained no starter files.")
    except ValueError as exc:
        parse_err = exc

    if parsed is None:
        retry_prompt = f"""Your previous JSON output could not be parsed ({parse_err}).
Regenerate a COMPACT, strictly valid JSON scaffold for "{effective_title}".

Paper Notes:
{content_excerpt[:2000] or effective_title}

Strict Formatting Rules:
- Return ONLY a single valid JSON object (no markdown fences, no commentary).
- Keep EVERY file concise (<60 lines) and strictly escape all double quotes (\\") and newlines (\\n) inside JSON string values.
- Provide exactly keys "summary", "references", "tasks", and "files" containing README.md, requirements.txt, and main.py (CPU-only numpy/sklearn/stdlib printing a JSON metrics line)."""
        try:
            retry_reply = await call_llm(
                retry_prompt,
                system_prompt=SYSTEM_PROMPT,
                config=llm_config,
                timeout=90.0,
                json_mode=True,
            )
            candidate = _extract_json_object(retry_reply)
            if _normalize_files(candidate.get("files")):
                parsed = candidate
        except Exception:
            parsed = None

    fallback_refs = _default_references_from_internet(internet)
    if parsed is None:
        parsed = _build_fallback_scaffold(
            paper_title=effective_title,
            paper_url=internet["url"] or "",
            content_excerpt=content_excerpt,
            references=fallback_refs,
        )

    summary = str(parsed.get("summary") or "").strip()
    references = _normalize_references(parsed.get("references")) or fallback_refs
    tasks = _normalize_tasks(parsed.get("tasks"))
    files = _normalize_files(parsed.get("files"))
    if not files:
        fallback = _build_fallback_scaffold(
            paper_title=effective_title,
            paper_url=internet["url"] or "",
            content_excerpt=content_excerpt,
            references=fallback_refs,
        )
        files = fallback["files"]
        tasks = tasks or fallback["tasks"]
        summary = summary or fallback["summary"]

    written_files: list[str] = []
    for item in files:
        result = project_sandbox.write_file(storage_scope, item["path"], item["content"])
        written_files.append(result["path"])

    verification = {
        "ran": False,
        "exit_code": None,
        "stdout": "",
        "stderr": "",
        "repaired": False,
        "attempts": 0,
        "passed": False,
        "summary": "",
        "issues": [],
        "iterations": 0,
    }
    if auto_verify:
        verify_goal = (paper_goal or "").strip() or (
            f"Reproduce '{effective_title}' cleanly on CPU and compute real quantitative metrics. "
            f"{content_excerpt[:400]}".strip()
        )
        verification = await _verify_and_repair_sandbox(
            sandbox_scope=storage_scope,
            paper_title=effective_title,
            files=files,
            memory_summary=memory_summary,
            llm_config=llm_config,
            goal=verify_goal,
            verifier_config=verifier_config,
            db=db,
            workspace_id=workspace_id,
            max_repairs=3,
        )
        if verification.get("passed") and tasks:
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
    verifier_config: dict | None = None,
    goal: str = "",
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
        verifier_config=verifier_config,
        paper_goal=goal,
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
            ver_passed = bool(ver.get("passed")) if "passed" in ver else (exit_code == 0)
            stdout_tail = (ver.get("stdout") or ver.get("stderr") or "").strip()[-800:]
            cur.execute(
                """
                INSERT INTO nodes (id, workspace_id, type, title, content, metadata_json, tags_json, pos_x, pos_y)
                VALUES (%s, %s, 'result', %s, %s, %s, %s, %s, %s)
                """,
                (
                    result_node_id,
                    workspace_id,
                    f"Verified Demo (exit {exit_code})" if ver_passed else f"Needs Review (exit {exit_code})",
                    stdout_tail or "Executed main.py inside isolated sandbox.",
                    json.dumps(
                        {
                            "source": "sandbox_autopilot",
                            "exit_code": exit_code,
                            "repaired": ver.get("repaired", False),
                            "passed": ver_passed,
                            "verifier_summary": ver.get("summary") or "",
                            "iterations": ver.get("iterations", ver.get("attempts", 1)),
                        }
                    ),
                    json.dumps(["sandbox", "verified" if ver_passed else "needs_review"]),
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
                    f"{'Verified' if ver.get('passed') else 'Completed'} main.py in "
                    f"{ver.get('iterations', ver.get('attempts', 1))} iteration(s)"
                    + (" (auto-repaired runtime/verifier issues)." if ver.get("repaired") else ".")
                    + (f" Verifier: {ver.get('summary')}" if ver.get("summary") else "")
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
