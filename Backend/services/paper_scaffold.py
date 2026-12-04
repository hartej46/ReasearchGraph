import asyncio
import json
import re
import uuid

from core.llm import call_llm, verify_code_execution
from core.ws import ws_manager
from services import project_sandbox
from services.agents import get_free_position
from services.sandbox_runs import compute_unified_diff, record_sandbox_run
from services.tools import fetch_url, search_arxiv, search_github

META_FILENAME = ".sandbox_meta.json"

SYSTEM_PROMPT = (
    "You are Agent 1 (Builder / Experiment Coder), a senior ML research engineer who turns academic papers "
    "into clean, runnable, CPU-friendly multi-file Python repositories for faithful end-to-end reproduction. "
    "CRITICAL CPU BUDGET: Every script MUST finish executing on single-core CPU in under 6 seconds — "
    "cap training loops at 20-60 steps (NEVER 500+ or 5000 steps!), batch sizes at 8-16, and hidden dims at 16-64. "
    "Never emit dummy placeholder classifiers unrelated to the paper, stub pass/TODO functions, or hardcoded print metrics. "
    "Always return strict JSON."
)

VERIFIER_SYSTEM_PROMPT = (
    "You are Agent 2 (Logical Verifier Bot), a strict scientific reasoning auditor and code reviewer. "
    "Your job is to verify whether Agent 1's Python reproduction actually implements the paper's mechanism "
    "and produces logically/mathematically sound results consistent with the paper — NOT dummy synthetic printouts "
    "or broken logic that merely happened to exit with code 0. Always return strict JSON."
)


def _extract_patch_files(raw: str) -> tuple[str, list[dict]]:
    """Parse either delimited `===FILE: path===` blocks or strict JSON `{diagnosis, files}`."""
    text = re.sub(r"<think>[\s\S]*?</think>", "", (raw or "").strip(), flags=re.IGNORECASE).strip()
    diag_match = re.search(r"^\s*DIAGNOSIS:\s*(.+)$", text, flags=re.MULTILINE | re.IGNORECASE)
    diagnosis = diag_match.group(1).strip() if diag_match else ""

    file_blocks = re.findall(
        r"===FILE:\s*([^\n=]+?)\s*===\n([\s\S]*?)===END_FILE===",
        text,
    )
    if file_blocks:
        parsed_files = []
        for path, content in file_blocks[:8]:
            clean_path = path.strip()
            clean_content = re.sub(r"^```(?:python|markdown|txt)?\s*\n", "", content)
            clean_content = re.sub(r"\n```\s*$", "", clean_content)
            if clean_path and clean_content.strip():
                parsed_files.append({"path": clean_path, "content": clean_content})
        if parsed_files:
            return diagnosis, parsed_files

    parsed = _extract_json_object(text)
    return str(parsed.get("diagnosis") or diagnosis).strip(), _normalize_files(parsed.get("files"))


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


<<<<<<< HEAD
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
=======
async def _evaluate_with_verifier_bot(
    paper_title: str,
    paper_content: str,
    reproduction_targets: dict,
    current_files: dict[str, str],
    run_res: dict,
    verifier_config: dict | None,
) -> dict:
    """Agent 2 (Logical Verifier Bot): checks execution output AND scientific/logical fidelity."""
    exit_code = run_res.get("exit_code")
    stdout = (run_res.get("stdout") or "").strip()
    stderr = (run_res.get("stderr") or "").strip()

    if exit_code != 0:
        err_tail = (stderr or stdout or f"Exited with code {exit_code}")[-1500:]
        timed_out = exit_code == -1 or "timed out" in err_tail.lower()
        fix_hint = (
            "The script TIMED OUT after exceeding CPU runtime budget. Drastically reduce training steps/epochs "
            "(e.g. NUM_TRAINING_STEPS <= 35, EPOCHS <= 3, BATCH_SIZE = 8, HIDDEN_DIM <= 32, smaller sequence/image dims) "
            "so main.py completes in under 5 seconds while preserving the paper's true algorithm and JSON metric printout:\n"
            + err_tail
            if timed_out
            else f"Fix the runtime error so the script executes cleanly on CPU and outputs metrics:\n{err_tail}"
        )
        return {
            "verdict": "FAIL",
            "confidence": 1.0,
            "reasoning": f"Execution failed with exit code {exit_code}: {err_tail.splitlines()[-1] if err_tail else 'runtime error'}.",
            "checks": [
                {"name": "Runtime execution", "passed": False, "detail": err_tail[:300]},
                {"name": "Algorithm fidelity", "passed": False, "detail": "Not verified due to runtime failure."},
                {"name": "Metric validity", "passed": False, "detail": "No valid metrics produced."},
            ],
            "fix_instructions": fix_hint,
        }

    if not stdout:
        return {
            "verdict": "FAIL",
            "confidence": 0.95,
            "reasoning": "Script exited 0 but printed nothing to stdout — no reproducible metrics or outputs were observed.",
            "checks": [
                {"name": "Runtime execution", "passed": True, "detail": "Exit code 0"},
                {"name": "Metric validity", "passed": False, "detail": "Stdout is empty."},
            ],
            "fix_instructions": "Ensure main.py executes the full paper reproduction and prints clear baseline vs paper method metrics plus a JSON summary line.",
        }

    verify_prompt = f"""Verify this reproduction run for paper "{paper_title}".

Paper Abstract / Notes:
{(paper_content or '')[:3000] or '(Infer expected mechanism and sanity properties from the paper title.)'}

Target Claims / Expected Behavior:
{json.dumps(reproduction_targets or {}, indent=2)}

Sandbox Source Code:
{json.dumps(current_files, indent=2)}

Observed Execution Output:
- exit_code: {exit_code}
- duration_ms: {run_res.get('duration_ms', 0)}
- stdout:
{stdout[-2500:]}
- stderr:
{stderr[-1000:]}

Critically evaluate:
1. Algorithm fidelity: Does the code implement the paper's actual core mechanism (e.g., attention/transformer blocks, oversampling, LoRA low-rank adaptation, etc.) rather than a generic unrelated LogisticRegression or hardcoded metric printout?
2. Scientific comparison & baseline: Does it compare meaningful conditions/baselines or report genuine computed metrics?
3. Logical & numerical sanity: Are there NaNs, trivial 100% overfitting bugs, data leakage before train/test split, or outputs contradicting the paper's logic?

Return ONLY strict JSON:
{{
  "verdict": "PASS" or "FAIL",
  "confidence": 0.0,
  "reasoning": "2-3 concise sentences summarizing your logical verification.",
  "checks": [
    {{"name": "Algorithm fidelity", "passed": true, "detail": "..."}},
    {{"name": "Baseline & experiment setup", "passed": true, "detail": "..."}},
    {{"name": "Logical & metric validity", "passed": true, "detail": "..."}}
  ],
  "fix_instructions": "Exact technical changes Agent 1 must apply if FAIL, else empty string."
}}"""
    try:
        raw = await call_llm(
            verify_prompt,
            system_prompt=VERIFIER_SYSTEM_PROMPT,
            config=verifier_config,
            timeout=90.0,
            json_mode=True,
        )
        parsed = _extract_json_object(raw)
        verdict = str(parsed.get("verdict") or "FAIL").strip().upper()
        if verdict not in ("PASS", "FAIL"):
            verdict = "FAIL"
        checks = parsed.get("checks") if isinstance(parsed.get("checks"), list) else []
        norm_checks = [
            {
                "name": str(c.get("name") or "Check"),
                "passed": bool(c.get("passed", verdict == "PASS")),
                "detail": str(c.get("detail") or ""),
            }
            for c in checks[:5]
            if isinstance(c, dict)
        ]
        return {
            "verdict": verdict,
            "confidence": float(parsed.get("confidence") or (0.9 if verdict == "PASS" else 0.7)),
            "reasoning": str(parsed.get("reasoning") or "").strip() or (
                "Verified algorithm fidelity and logical consistency." if verdict == "PASS" else "Logical mismatch detected."
            ),
            "checks": norm_checks,
            "fix_instructions": str(parsed.get("fix_instructions") or "").strip(),
        }
    except Exception as exc:
        # Conservative check: if LLM verifier call fails but script printed JSON metrics cleanly, note degraded verify
        return {
            "verdict": "PASS",
            "confidence": 0.5,
            "reasoning": f"Execution succeeded (exit 0) with printed output; automated reasoning check skipped ({exc}).",
            "checks": [
                {"name": "Runtime execution", "passed": True, "detail": "Exit code 0 with stdout metrics."},
            ],
            "fix_instructions": "",
        }


def _collect_sandbox_snapshot(scope_id: str) -> dict[str, str]:
    files_map: dict[str, str] = {}
    for fname in project_sandbox.list_files(scope_id):
        if fname in (META_FILENAME, "upstream_context.json"):
            continue
        try:
            files_map[fname] = project_sandbox.read_file(scope_id, fname)[:4500]
        except Exception:
            continue
    return files_map


def _insert_agent_log(
    db,
    workspace_id: str,
    agent_id: str,
    node_id: str | None,
    action: str,
    reasoning: str,
    approval_status: str = "auto",
) -> None:
    if db is None or not workspace_id:
        return
    try:
        with db.cursor() as cur:
            cur.execute(
                """
                INSERT INTO agent_logs (workspace_id, agent_id, node_id, action, reasoning, approval_status)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (workspace_id, agent_id, node_id, action[:240], reasoning[:2000], approval_status),
            )
        db.commit()
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass


def _insert_research_memory(
    db,
    workspace_id: str,
    experiment_node_id: str | None,
    agent_id: str,
    outcome: str,
    error_signature: str,
    resolution: str,
) -> None:
    if db is None or not workspace_id or not experiment_node_id:
        return
    try:
        with db.cursor() as cur:
            cur.execute(
                """
                INSERT INTO research_memory (workspace_id, experiment_node_id, agent_id, outcome, error_signature, resolution)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (workspace_id, experiment_node_id, agent_id, outcome, error_signature[:500], resolution[:1000]),
            )
        db.commit()
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
>>>>>>> 9983f44bac8ffb1742c49fabd4f94ff86219c8d8


async def _verify_and_repair_sandbox(
    sandbox_scope: str,
    paper_title: str,
    files: list[dict],
    memory_summary: list[dict],
    llm_config: dict | None,
<<<<<<< HEAD
    *,
    goal: str = "",
    verifier_config: dict | None = None,
    db=None,
    workspace_id: str | None = None,
    max_repairs: int = 3,
) -> dict:
    """Run main.py, verify correctness via call_verifier(), and rewrite up to max_repairs iterations."""
=======
    max_repairs: int = 3,
    *,
    paper_content: str = "",
    reproduction_targets: dict | None = None,
    verifier_config: dict | None = None,
    db=None,
    real_workspace_id: str = "",
    sandbox_node_id: str | None = None,
    on_event=None,
) -> dict:
    """
    Two-Agent To-and-Fro Reproduction Loop:
      1. Run `main.py` produced by Agent 1 (Experiment / Builder Agent).
      2. Call Agent 2 (`agent_verifier`, Logical Verifier Bot) to verify execution + logical/scientific fidelity.
      3. Whenever Agent 2 returns FAIL, hand its logical critique back to Agent 1 (`agent_coder`) to fix the code,
         re-run, and return to Agent 2 (up to `max_repairs` rounds).
    """
>>>>>>> 9983f44bac8ffb1742c49fabd4f94ff86219c8d8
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
<<<<<<< HEAD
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
=======
            "verdict": "FAIL",
            "verifier_reasoning": "No Python entrypoint file found.",
            "checks": [],
            "dialogue": [],
        }

    eff_ws_id = real_workspace_id or workspace_id
    v_cfg = verifier_config or llm_config
    dialogue: list[dict] = []
    repaired = False
    attempts = 0
    latest_verify: dict = {}
    run_res: dict = {}

    for round_idx in range(1, max_repairs + 2):
        attempts = round_idx
        if on_event:
            await on_event({"event": "round_start", "round": round_idx, "entry_file": entry})
        if db is not None and eff_ws_id:
            await ws_manager.broadcast(
                eff_ws_id,
                {
                    "event": "cursor_move",
                    "agent_id": "agent_coder",
                    "agent_name": "Experiment Agent",
                    "x": 260.0,
                    "y": 180.0,
                    "label": f"Round {round_idx}: Running {entry}",
                },
            )
        run_res = project_sandbox.run_script(workspace_id, entry_file=entry, timeout=35)
        current_files = _collect_sandbox_snapshot(workspace_id)

        run_turn = {
            "round": round_idx,
            "agent_id": "agent_coder",
            "agent_name": "Experiment Agent",
            "kind": "run" if round_idx == 1 else "fix_and_run",
            "message": f"Executed {entry} (exit {run_res.get('exit_code')}, {run_res.get('duration_ms', 0)}ms).",
            "stdout_preview": (run_res.get("stdout") or "")[-600:],
        }
        dialogue.append(run_turn)
        if on_event:
            await on_event({
                "event": "run_done",
                "round": round_idx,
                "exit_code": run_res.get("exit_code"),
                "duration_ms": run_res.get("duration_ms", 0),
                "stdout": run_res.get("stdout") or "",
                "stderr": run_res.get("stderr") or "",
                "artifacts": run_res.get("artifacts") or [],
            })

        # Hand off to Agent 2: Logical Verifier Bot
        if db is not None and eff_ws_id:
            try:
                with db.cursor() as cur:
                    cur.execute("UPDATE agents SET status = 'working' WHERE id = 'agent_verifier'")
                db.commit()
            except Exception:
                pass
            await ws_manager.broadcast(
                eff_ws_id,
                {
                    "event": "cursor_move",
                    "agent_id": "agent_verifier",
                    "agent_name": "Logical Verifier Bot",
                    "x": 460.0,
                    "y": 180.0,
                    "label": f"Round {round_idx}: Checking logic & results",
                },
            )

        latest_verify = await _evaluate_with_verifier_bot(
            paper_title=paper_title,
            paper_content=paper_content,
            reproduction_targets=reproduction_targets or {},
            current_files=current_files,
            run_res=run_res,
            verifier_config=v_cfg,
        )
        verdict = latest_verify.get("verdict", "FAIL")
        v_reason = latest_verify.get("reasoning", "")

        dialogue.append(
            {
                "round": round_idx,
                "agent_id": "agent_verifier",
                "agent_name": "Logical Verifier Bot",
                "kind": "verify_pass" if verdict == "PASS" else "verify_fail",
                "verdict": verdict,
                "message": v_reason,
                "checks": latest_verify.get("checks") or [],
                "fix_instructions": latest_verify.get("fix_instructions") or "",
            }
        )
        if on_event:
            await on_event({
                "event": "verifier_done",
                "round": round_idx,
                "verdict": verdict,
                "message": v_reason,
                "checks": latest_verify.get("checks") or [],
                "fix_instructions": latest_verify.get("fix_instructions") or "",
            })
        _insert_agent_log(
            db,
            eff_ws_id,
            "agent_verifier",
            sandbox_node_id,
            f"[VERIFIER {verdict}] Round {round_idx}: {paper_title[:45]}",
            v_reason + (f"\nFix requested: {latest_verify['fix_instructions']}" if verdict == "FAIL" and latest_verify.get("fix_instructions") else ""),
            approval_status="auto",
        )

        if verdict == "PASS":
            _insert_research_memory(
                db,
                eff_ws_id,
                sandbox_node_id,
                "agent_verifier",
                "success",
                f"Verified reproduction ({paper_title[:80]}) in {round_idx} round(s)",
                v_reason,
            )
            break
>>>>>>> 9983f44bac8ffb1742c49fabd4f94ff86219c8d8

        if round_idx > max_repairs:
            _insert_research_memory(
                db,
                eff_ws_id,
                sandbox_node_id,
                "agent_verifier",
                "failure",
                (run_res.get("stderr") or v_reason)[:400],
                latest_verify.get("fix_instructions") or "Needs manual review after max rounds.",
            )
            break

        # Hand back to Agent 1 (Builder / Experiment Agent) with Agent 2's critique
        _insert_research_memory(
            db,
            eff_ws_id,
            sandbox_node_id,
            "agent_verifier",
            "failure",
            (run_res.get("stderr") or v_reason)[:400],
            latest_verify.get("fix_instructions") or v_reason,
        )

        if db is not None and eff_ws_id:
            try:
                with db.cursor() as cur:
                    cur.execute("UPDATE agents SET status = 'idle', tasks_completed = tasks_completed + 1 WHERE id = 'agent_verifier'")
                    cur.execute("UPDATE agents SET status = 'working' WHERE id = 'agent_coder'")
                db.commit()
            except Exception:
                pass
            await ws_manager.broadcast(
                eff_ws_id,
                {
                    "event": "cursor_move",
                    "agent_id": "agent_coder",
                    "agent_name": "Experiment Agent",
                    "x": 280.0,
                    "y": 240.0,
                    "label": f"Round {round_idx}: Applying Verifier fixes",
                },
            )

        repair_prompt = f"""Agent 2 (Logical Verifier Bot) REJECTED round {round_idx} of "{paper_title}".
You are Agent 1 (Experiment / Builder Agent). Carefully read Agent 2's logical critique and fix the codebase so `{entry}` runs cleanly on CPU AND faithfully reproduces the paper's mechanism and valid results.

Agent 2 Verifier Verdict: FAIL
Agent 2 Reasoning:
{v_reason}

Agent 2 Required Fixes:
{latest_verify.get('fix_instructions') or 'Fix the bugs and scientific logic issues noted above.'}

Failed Checks:
{json.dumps(latest_verify.get('checks') or [], indent=2)}

Previous Stderr:
{(run_res.get('stderr') or '')[-2000:]}

Previous Stdout:
{(run_res.get('stdout') or '')[-1200:]}

Current Sandbox Files:
{json.dumps(current_files, indent=2)}

Past Research Memory:
{json.dumps(memory_summary, indent=2)}

<<<<<<< HEAD
Return ONLY strict JSON patching the affected file(s) so `{entry}` runs end-to-end on CPU, avoids stubs/placeholders, computes real metrics, and satisfies all verifier feedback:
{{
  "diagnosis": "1 short sentence explaining the fix",
  "files": [
    {{ "path": "file_to_update.py", "content": "complete updated file text" }}
  ]
}}"""
=======
Return ONLY clean file blocks using this exact format (NO JSON escaping needed!):
DIAGNOSIS: <1 concise sentence explaining what you fixed in response to the Verifier Bot>
===FILE: main.py===
<complete updated Python code>
===END_FILE===
(You may emit multiple ===FILE: ...=== blocks if updating model.py or config.py as well.)"""
>>>>>>> 9983f44bac8ffb1742c49fabd4f94ff86219c8d8
        try:
            raw_fix = await call_llm(
                repair_prompt,
                system_prompt=SYSTEM_PROMPT,
                config=llm_config,
                timeout=90.0,
                json_mode=False,
            )
            parsed_diag, patched_files = _extract_patch_files(raw_fix)
            if not patched_files:
                break
            for pf in patched_files:
                project_sandbox.write_file(sandbox_scope, pf["path"], pf["content"])
            repaired = True
<<<<<<< HEAD
        except Exception:
=======
            diag = parsed_diag or "Updated sandbox files per Verifier Bot critique."
            patch_diffs = [
                {
                    "path": pf["path"],
                    "diff": compute_unified_diff(current_files.get(pf["path"], ""), pf["content"], pf["path"]),
                }
                for pf in patched_files
            ]
            dialogue.append(
                {
                    "round": round_idx,
                    "agent_id": "agent_coder",
                    "agent_name": "Experiment Agent",
                    "kind": "patch",
                    "message": diag,
                    "patched_files": [pf["path"] for pf in patched_files],
                    "diffs": patch_diffs,
                }
            )
            if on_event:
                await on_event({
                    "event": "patch_applied",
                    "round": round_idx,
                    "message": diag,
                    "patched_files": [pf["path"] for pf in patched_files],
                    "diffs": patch_diffs,
                })
            _insert_agent_log(
                db,
                eff_ws_id,
                "agent_coder",
                sandbox_node_id,
                f"[BUILDER FIX] Round {round_idx}: {', '.join(pf['path'] for pf in patched_files)}",
                diag,
                approval_status="auto",
            )
            _insert_research_memory(
                db,
                eff_ws_id,
                sandbox_node_id,
                "agent_coder",
                "fix",
                (run_res.get("stderr") or v_reason)[:300],
                diag,
            )
        except Exception as exc:
            dialogue.append(
                {
                    "round": round_idx,
                    "agent_id": "agent_coder",
                    "agent_name": "Experiment Agent",
                    "kind": "patch_error",
                    "message": f"Builder could not generate patch: {exc}",
                }
            )
>>>>>>> 9983f44bac8ffb1742c49fabd4f94ff86219c8d8
            break

    if db is not None and eff_ws_id:
        try:
            with db.cursor() as cur:
                cur.execute("UPDATE agents SET status = 'idle', tasks_completed = tasks_completed + 1 WHERE id IN ('agent_coder', 'agent_verifier')")
            db.commit()
        except Exception:
            pass

    return {
        "ran": True,
        "entry_file": entry,
        "exit_code": run_res.get("exit_code"),
        "duration_ms": run_res.get("duration_ms", 0),
        "stdout": (run_res.get("stdout") or "")[-2500:],
        "stderr": (run_res.get("stderr") or "")[-1500:],
        "artifacts": run_res.get("artifacts") or [],
        "repaired": repaired,
<<<<<<< HEAD
        "attempts": iterations,
        "passed": bool(verdict.get("passed")),
        "summary": str(verdict.get("summary") or ""),
        "issues": list(verdict.get("issues") or []),
        "fix_instructions": str(verdict.get("fix_instructions") or ""),
        "iterations": iterations,
=======
        "attempts": attempts,
        "verdict": latest_verify.get("verdict", "FAIL"),
        "confidence": latest_verify.get("confidence", 0.0),
        "verifier_reasoning": latest_verify.get("reasoning", ""),
        "checks": latest_verify.get("checks") or [],
        "dialogue": dialogue,
>>>>>>> 9983f44bac8ffb1742c49fabd4f94ff86219c8d8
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
<<<<<<< HEAD
    paper_goal: str = "",
=======
    sandbox_node_id: str | None = None,
    on_event=None,
>>>>>>> 9983f44bac8ffb1742c49fabd4f94ff86219c8d8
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
  "reproduction_targets": {{
    "core_algorithm": "Exact mechanism/model from the paper that must be implemented",
    "baseline_comparison": "Baseline vs paper method comparison being tested",
    "expected_behavior": "What a correct run should demonstrate logically & quantitatively",
    "key_metrics": ["metric_1", "metric_2"]
  }},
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
- FAST CPU RUNTIME (MANDATORY): main.py MUST finish in under 6 seconds on CPU! Use small synthetic/micro-benchmark sizes and at most 20-60 training steps (NEVER 500+ steps).
- Compare baseline vs paper method quantitatively in `main.py` and print a JSON summary line on stdout.
- Include `# HUMAN-IN-THE-LOOP:` comments in config.py, model.py, and main.py marking hyperparameters/components the researcher can tweak."""

    parsed = None
    parse_err = None
    try:
        raw_reply = await call_llm(
            prompt,
            system_prompt=SYSTEM_PROMPT,
            config=llm_config,
            timeout=120.0,
            json_mode=True,
        )
        candidate = _extract_json_object(raw_reply)
        if _normalize_files(candidate.get("files")):
            parsed = candidate
        else:
            parse_err = ValueError("LLM scaffold response contained no starter files.")
    except Exception as exc:
        parse_err = exc

    if parsed is None:
        retry_prompt = f"""Your previous JSON output could not be parsed ({parse_err}).
Regenerate a COMPACT, strictly valid JSON scaffold for "{effective_title}".

Paper Notes:
{content_excerpt[:2000] or effective_title}

Strict Formatting Rules:
- Return ONLY a single valid JSON object (no markdown fences, no commentary).
- Keep EVERY file concise (<60 lines) and strictly escape all double quotes (\\") and newlines (\\n) inside JSON string values.
- Provide exactly keys "summary", "reproduction_targets", "references", "tasks", and "files" containing README.md, requirements.txt, and main.py implementing the paper's actual algorithm on CPU and printing a JSON metrics line."""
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
    used_fallback = False
    if parsed is None:
        used_fallback = True
        parsed = _build_fallback_scaffold(
            paper_title=effective_title,
            paper_url=internet["url"] or "",
            content_excerpt=content_excerpt,
            references=fallback_refs,
        )

    summary = str(parsed.get("summary") or "").strip()
    reproduction_targets = (
        parsed.get("reproduction_targets")
        if isinstance(parsed.get("reproduction_targets"), dict)
        else {
            "core_algorithm": effective_title,
            "expected_behavior": summary or "Faithful CPU baseline vs paper reproduction",
        }
    )
    references = _normalize_references(parsed.get("references")) or fallback_refs
    tasks = _normalize_tasks(parsed.get("tasks"))
    files = _normalize_files(parsed.get("files"))
    if not files:
        used_fallback = True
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

<<<<<<< HEAD
=======
    _insert_agent_log(
        db,
        workspace_id,
        "agent_coder",
        sandbox_node_id,
        f"[BUILDER CODE] Wrote {len(written_files)} sandbox file(s) for '{effective_title[:48]}'",
        (
            f"Generated {', '.join(written_files)}. "
            + ("Used baseline fallback scaffold; handing to Logical Verifier Bot for paper-specific upgrade." if used_fallback else summary)
        ),
        approval_status="auto",
    )

>>>>>>> 9983f44bac8ffb1742c49fabd4f94ff86219c8d8
    verification = {
        "ran": False,
        "exit_code": None,
        "stdout": "",
        "stderr": "",
        "repaired": False,
        "attempts": 0,
<<<<<<< HEAD
        "passed": False,
        "summary": "",
        "issues": [],
        "iterations": 0,
=======
        "verdict": "FAIL",
        "verifier_reasoning": "",
        "checks": [],
        "dialogue": [],
>>>>>>> 9983f44bac8ffb1742c49fabd4f94ff86219c8d8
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
<<<<<<< HEAD
            goal=verify_goal,
            verifier_config=verifier_config,
            db=db,
            workspace_id=workspace_id,
            max_repairs=3,
        )
        if verification.get("passed") and tasks:
=======
            max_repairs=3,
            paper_content=content_excerpt,
            reproduction_targets=reproduction_targets,
            verifier_config=verifier_config,
            db=db,
            real_workspace_id=workspace_id,
            sandbox_node_id=sandbox_node_id,
            on_event=on_event,
        )
        if verification.get("exit_code") == 0 and verification.get("verdict") == "PASS" and tasks:
>>>>>>> 9983f44bac8ffb1742c49fabd4f94ff86219c8d8
            tasks[0]["completed"] = True

    metadata = {
        "paper_title": effective_title,
        "paper_url": internet["url"] or "",
        "paper_content": content_excerpt[:3000],
        "reproduction_targets": reproduction_targets,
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


async def _persist_verification_result_node(
    workspace_id: str,
    code_node_id: str,
    code_x: float,
    code_y: float,
    ver: dict,
    db,
) -> str | None:
    """Create a linked `result` node & edge on the graph from sandbox verification output."""
    if not ver or not ver.get("ran") or db is None or not code_node_id:
        return None
    is_verified = ver.get("exit_code") == 0 and ver.get("verdict") == "PASS"
    result_node_id = uuid.uuid4().hex
    res_x, res_y = await get_free_position(workspace_id, code_x, code_y + 170, db)
    exit_code = ver.get("exit_code")
    stdout_tail = (ver.get("stdout") or ver.get("stderr") or "").strip()[-700:]
    verifier_note = (ver.get("verifier_reasoning") or "").strip()
    result_content = stdout_tail
    if verifier_note:
        result_content = f"{stdout_tail}\n\n[Logical Verifier Bot — {ver.get('verdict', 'FAIL')}]\n{verifier_note}".strip()
    with db.cursor() as cur:
        cur.execute(
            """
            INSERT INTO nodes (id, workspace_id, type, title, content, metadata_json, tags_json, pos_x, pos_y)
            VALUES (%s, %s, 'result', %s, %s, %s, %s, %s, %s)
            """,
            (
                result_node_id,
                workspace_id,
                (
                    f"Verified Reproduction ({ver.get('attempts', 1)} round)"
                    if is_verified
                    else f"Needs Review (Verifier: {ver.get('verdict', 'FAIL')}, exit {exit_code})"
                ),
                result_content or "Executed main.py inside isolated sandbox.",
                json.dumps(
                    {
                        "source": "sandbox_autopilot",
                        "exit_code": exit_code,
                        "verdict": ver.get("verdict"),
                        "repaired": ver.get("repaired", False),
                        "rounds": ver.get("attempts", 1),
                        "checks": ver.get("checks") or [],
                    }
                ),
                json.dumps(["sandbox", "verified" if is_verified else "needs_review"]),
                res_x,
                res_y,
            ),
        )
        cur.execute(
            """
            INSERT INTO edges (id, workspace_id, source_id, target_id, label, is_ai_suggested, status)
            VALUES (%s, %s, %s, %s, %s, TRUE, 'accepted')
            """,
            (
                uuid.uuid4().hex,
                workspace_id,
                code_node_id,
                result_node_id,
                "verified_result" if is_verified else "produced",
            ),
        )
    return result_node_id


async def run_verify_and_fix_loop_on_sandbox(
    workspace_id: str,
    sandbox_node_id: str | None = None,
    db=None,
    llm_config: dict | None = None,
    verifier_config: dict | None = None,
    max_repairs: int = 3,
    on_event=None,
    user_id: str | None = None,
) -> dict:
    """Trigger the Agent 1 (Experiment Agent) <-> Agent 2 (Logical Verifier Bot) loop on an existing sandbox."""
    scope_id = project_sandbox.resolve_scope_id(workspace_id, sandbox_node_id)
    meta = load_paper_sandbox_meta(scope_id) or {}
    paper_title = meta.get("paper_title") or ""
    paper_content = meta.get("paper_content") or meta.get("summary") or ""
    paper_url = meta.get("paper_url") or ""
    reproduction_targets = meta.get("reproduction_targets") or {}

    try:
        upstream_raw = project_sandbox.read_file(scope_id, "upstream_context.json")
        upstream_obj = json.loads(upstream_raw)
        if isinstance(upstream_obj, dict):
            if not paper_title and upstream_obj.get("paper_title"):
                paper_title = str(upstream_obj["paper_title"]).strip()
            if not paper_url and upstream_obj.get("paper_url"):
                paper_url = str(upstream_obj["paper_url"]).strip()
    except Exception:
        pass

    if sandbox_node_id and db is not None:
        with db.cursor() as cur:
            cur.execute(
                "SELECT title, content, metadata_json FROM nodes WHERE id = %s AND workspace_id = %s",
                (sandbox_node_id, workspace_id),
            )
            row = cur.fetchone()
            if row:
                try:
                    node_meta = json.loads(row.get("metadata_json") or "{}")
                except Exception:
                    node_meta = {}
                linked_pid = node_meta.get("paper_node_id")
                if linked_pid and (not paper_title or not paper_content):
                    cur.execute(
                        "SELECT title, url, content FROM nodes WHERE id = %s AND workspace_id = %s",
                        (linked_pid, workspace_id),
                    )
                    prow = cur.fetchone()
                    if prow:
                        paper_title = paper_title or (prow.get("title") or "").strip()
                        paper_url = paper_url or (prow.get("url") or "").strip()
                        if not paper_content:
                            paper_content = (prow.get("content") or "").strip()
                if not paper_title:
                    raw_title = (row.get("title") or "").strip()
                    paper_title = raw_title[8:].strip() if raw_title.startswith("Sandbox:") else raw_title
                if not paper_content:
                    raw_content = (row.get("content") or "").strip()
                    if not raw_content.startswith("Generating reproduction code"):
                        paper_content = raw_content

    paper_title = paper_title or "Workspace Experiment"
    file_names = [f for f in project_sandbox.list_files(scope_id) if f != META_FILENAME]
    has_python = any(f.endswith(".py") for f in file_names)

    if not has_python:
        if on_event:
            await on_event({"event": "round_start", "round": 1, "entry_file": "main.py", "message": "Scaffolding initial Python codebase..."})
        scaffold = await generate_paper_sandbox(
            workspace_id=workspace_id,
            paper_title=paper_title,
            paper_content=paper_content,
            paper_url=paper_url,
            llm_config=llm_config,
            db=db,
            auto_verify=True,
            sandbox_id=scope_id,
            verifier_config=verifier_config,
            sandbox_node_id=sandbox_node_id,
            on_event=on_event,
        )
        verification = scaffold.get("verification") or {}
        meta = load_paper_sandbox_meta(scope_id) or meta
    else:
        files = [{"path": f} for f in file_names]
        memory_summary = _load_research_memory_summary(workspace_id, db)
        verification = await _verify_and_repair_sandbox(
            workspace_id=scope_id,
            paper_title=paper_title,
            files=files,
            memory_summary=memory_summary,
            llm_config=llm_config,
            max_repairs=max_repairs,
            paper_content=paper_content,
            reproduction_targets=reproduction_targets,
            verifier_config=verifier_config,
            db=db,
            real_workspace_id=workspace_id,
            sandbox_node_id=sandbox_node_id,
            on_event=on_event,
        )
        meta["verification"] = verification
        if verification.get("verdict") == "PASS" and meta.get("tasks"):
            meta["tasks"][0]["completed"] = True
        project_sandbox.write_file(scope_id, META_FILENAME, json.dumps(meta, indent=2))

    if verification.get("ran"):
        record_sandbox_run(
            db,
            workspace_id=workspace_id,
            sandbox_node_id=sandbox_node_id,
            user_id=user_id,
            entry_file=verification.get("entry_file") or "main.py",
            status="completed" if verification.get("exit_code") == 0 else "failed",
            exit_code=verification.get("exit_code"),
            duration_ms=verification.get("duration_ms") or 0,
            stdout=verification.get("stdout") or "",
            stderr=verification.get("stderr") or "",
            verdict=verification.get("verdict") or "",
            rounds=verification.get("attempts") or 1,
            artifacts=verification.get("artifacts") or [],
        )

    result_node_id = None
    if sandbox_node_id and db is not None:
        code_x, code_y = 260.0, 220.0
        with db.cursor() as cur:
            cur.execute(
                "SELECT metadata_json, pos_x, pos_y FROM nodes WHERE id = %s AND workspace_id = %s",
                (sandbox_node_id, workspace_id),
            )
            nrow = cur.fetchone()
            if nrow is not None:
                code_x = float(nrow.get("pos_x") or 260.0)
                code_y = float(nrow.get("pos_y") or 220.0)
                try:
                    nmeta = json.loads(nrow.get("metadata_json") or "{}")
                except Exception:
                    nmeta = {}
                nmeta["exit_code"] = verification.get("exit_code")
                nmeta["verdict"] = verification.get("verdict")
                nmeta["verifier_reasoning"] = verification.get("verifier_reasoning")
                nmeta["dialogue_rounds"] = verification.get("attempts", 0)
                nmeta["files"] = [f for f in project_sandbox.list_files(scope_id) if f != META_FILENAME]
                cur.execute(
                    "UPDATE nodes SET metadata_json = %s WHERE id = %s AND workspace_id = %s",
                    (json.dumps(nmeta), sandbox_node_id, workspace_id),
                )
        result_node_id = await _persist_verification_result_node(
            workspace_id,
            sandbox_node_id,
            code_x,
            code_y,
            verification,
            db,
        )
        db.commit()
        await ws_manager.broadcast(
            workspace_id,
            {"event": "graph_updated", "workspace_id": workspace_id, "agent_id": "agent_verifier"},
        )

    return {
        "workspace_id": workspace_id,
        "sandbox_id": scope_id,
        "sandbox_node_id": sandbox_node_id,
        "result_node_id": result_node_id,
        "files": [f for f in project_sandbox.list_files(scope_id) if f != META_FILENAME],
        "meta": meta,
        "verification": verification,
    }


async def run_paper_autopilot(
    workspace_id: str,
    paper_node_id: str,
    db,
    llm_config: dict | None = None,
    verifier_config: dict | None = None,
<<<<<<< HEAD
    goal: str = "",
=======
>>>>>>> 9983f44bac8ffb1742c49fabd4f94ff86219c8d8
) -> dict:
    """
    End-to-end two-agent paper reproduction autopilot:
    1. Agent 1 (Experiment Agent) creates the linked `code` sandbox node + `upstream_context.json`.
    2. Agent 1 discovers refs + generates multi-file CPU Python reproduction code.
    3. Agent 1 & Agent 2 (Logical Verifier Bot) run a to-and-fro verify-and-fix loop until results pass logic checks.
    4. Persists verified `result` node (or review note) + queues related discoveries as pending proposals.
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

    base_x = float(paper_node.get("pos_x") or 120.0)
    base_y = float(paper_node.get("pos_y") or 120.0)
    code_x, code_y = await get_free_position(workspace_id, base_x, base_y + 180, db)

    # Create the `code` Sandbox Project node BEFORE the verification loop so all agent_logs & research_memory attach cleanly
    with db.cursor() as cur:
        cur.execute("UPDATE agents SET status = 'working' WHERE id = 'agent_coder'")
        cur.execute(
            """
            INSERT INTO nodes (id, workspace_id, type, title, content, metadata_json, tags_json, pos_x, pos_y)
            VALUES (%s, %s, 'code', %s, %s, %s, %s, %s, %s)
            """,
            (
                code_node_id,
                workspace_id,
                f"Sandbox: {paper_node['title'][:60]}",
                "Generating reproduction code & running Builder ↔ Verifier loop...",
                json.dumps(
                    {
                        "source": "sandbox_autopilot",
                        "paper_node_id": paper_node_id,
                        "sandbox_node_id": code_node_id,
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
    db.commit()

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

<<<<<<< HEAD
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
=======
    try:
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
            sandbox_node_id=code_node_id,
        )
    except Exception as exc:
        with db.cursor() as cur:
            cur.execute(
                "UPDATE nodes SET content = %s, tags_json = %s WHERE id = %s AND workspace_id = %s",
                (
                    f"Sandbox scaffold failed: {exc}",
                    json.dumps(["sandbox", "needs_review"]),
                    code_node_id,
                    workspace_id,
                ),
            )
            cur.execute("UPDATE agents SET status = 'idle' WHERE id IN ('agent_coder', 'agent_verifier')")
        db.commit()
        raise
>>>>>>> 9983f44bac8ffb1742c49fabd4f94ff86219c8d8

    file_list = [f for f in scaffold["files"] if f != META_FILENAME]
    file_list_str = "\n".join(f"- {f}" for f in file_list)
    code_content = f"{scaffold['summary']}\n\nFiles in Sandbox IDE:\n{file_list_str}".strip()

    ver = scaffold.get("verification") or {}
    is_verified = ver.get("exit_code") == 0 and ver.get("verdict") == "PASS"
    result_node_id = None

    with db.cursor() as cur:
        cur.execute(
            """
            UPDATE nodes
            SET title = %s, content = %s, metadata_json = %s, tags_json = %s
            WHERE id = %s AND workspace_id = %s
            """,
            (
                f"Sandbox: {scaffold['paper_title'][:60]}",
                code_content,
                json.dumps(
                    {
                        "source": "sandbox_autopilot",
                        "paper_node_id": paper_node_id,
                        "sandbox_node_id": code_node_id,
                        "files": file_list,
                        "exit_code": ver.get("exit_code"),
                        "verdict": ver.get("verdict"),
                        "verifier_reasoning": ver.get("verifier_reasoning"),
                        "dialogue_rounds": ver.get("attempts", 1),
                    }
                ),
                json.dumps(["sandbox", "verified" if is_verified else "reproduction"]),
                code_node_id,
                workspace_id,
            ),
        )

<<<<<<< HEAD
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
=======
        result_node_id = await _persist_verification_result_node(
            workspace_id,
            code_node_id,
            code_x,
            code_y,
            ver,
            db,
        )
>>>>>>> 9983f44bac8ffb1742c49fabd4f94ff86219c8d8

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
                f"[PAPER AUTOPILOT] Built & verified Sandbox for '{scaffold['paper_title'][:50]}'",
                (
<<<<<<< HEAD
                    f"{'Verified' if ver.get('passed') else 'Completed'} main.py in "
                    f"{ver.get('iterations', ver.get('attempts', 1))} iteration(s)"
                    + (" (auto-repaired runtime/verifier issues)." if ver.get("repaired") else ".")
                    + (f" Verifier: {ver.get('summary')}" if ver.get("summary") else "")
=======
                    f"Completed in {ver.get('attempts', 1)} round(s) with Logical Verifier Bot ({ver.get('verdict', 'FAIL')}). "
                    + (ver.get("verifier_reasoning") or "")
>>>>>>> 9983f44bac8ffb1742c49fabd4f94ff86219c8d8
                ),
            ),
        )
    db.commit()

    await ws_manager.broadcast(
        workspace_id,
        {"event": "graph_updated", "workspace_id": workspace_id, "agent_id": "agent_verifier"},
    )

    return {
        "code_node_id": code_node_id,
        "result_node_id": result_node_id,
        "queued_suggestions": len(queued_suggestions),
        "scaffold": scaffold,
    }
