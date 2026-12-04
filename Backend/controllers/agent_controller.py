import json
import os

from fastapi import HTTPException, Request, UploadFile

from core.llm import DEFAULT_MODELS, call_llm, call_llm_json
from core.ws import ws_manager
from models.schemas import (
    AgentCreateRequest,
    AgentRateRequest,
    AutoConnectRequest,
    ControllerDispatchRequest,
    EdgeReviewRequest,
    FetchUrlRequest,
    HarnessRequest,
    LLMTestRequest,
    LogDecision,
    WhatIfRequest,
)
from services.agents import (
    execute_experiment_with_debugger,
    request_experiment_approval,
    run_reader_and_clusterer,
    run_what_if_experiment,
)
from services.controller import (
    create_specialist_agent,
    dispatch_with_controller,
    rate_agent_score,
    set_agent_active,
)
from services.harness import execute_harness_action, run_agent_harness
from services.sandbox import (
    get_workspace_memory,
    run_general_experiment,
    suggest_next_experiments,
)
from services.tools import extract_pdf_upload, fetch_url


def extract_llm_config(request: Request) -> dict:
    has_groq_key = bool((os.getenv("GROQ_API_KEY") or "").strip())
    default_provider = (
        os.getenv("DEFAULT_LLM_PROVIDER") or ("groq" if has_groq_key else "ollama")
    ).strip().lower()
    default_model = (os.getenv("DEFAULT_LLM_MODEL") or "").strip()
    provider = (request.headers.get("X-LLM-Provider") or default_provider).strip().lower()
    model = (request.headers.get("X-LLM-Model") or (default_model if provider == default_provider else "")).strip()
    api_key = (request.headers.get("X-LLM-API-Key") or "").strip()
    if not api_key and provider == "gemini":
        api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    elif not api_key and provider == "groq":
        api_key = (os.getenv("GROQ_API_KEY") or "").strip()
    return {
        "provider": provider,
        "model": model,
        "api_key": api_key,
        "base_url": (request.headers.get("X-LLM-Base-URL") or "").strip().rstrip("/"),
    }


def extract_verifier_config(request: Request) -> dict | None:
    provider = (request.headers.get("X-Verifier-Provider") or "").strip().lower()
    model = (request.headers.get("X-Verifier-Model") or "").strip()
    api_key = (request.headers.get("X-Verifier-API-Key") or "").strip()
    if not (provider or model or api_key):
        return None
    return {
        "provider": provider,
        "model": model,
        "api_key": api_key,
    }


def list_all_agents(db) -> list[dict]:
    with db.cursor() as cur:
        cur.execute("SELECT * FROM agents ORDER BY is_active DESC, rating_score DESC, created_at ASC")
        return [dict(row) for row in cur.fetchall()]


def spawn_agent(body: AgentCreateRequest, db) -> dict:
    return create_specialist_agent(body.name, body.role, db)


def retire_agent(agent_id: str, db) -> dict:
    return set_agent_active(agent_id, False, db)


def reactivate_agent(agent_id: str, db) -> dict:
    return set_agent_active(agent_id, True, db)


def rate_agent(agent_id: str, body: AgentRateRequest, db) -> dict:
    return rate_agent_score(agent_id, body.delta, db)


async def controller_dispatch(
    workspace_id: str,
    body: ControllerDispatchRequest,
    llm_config: dict,
    db,
    verifier_config: dict | None = None,
) -> dict:
    return await dispatch_with_controller(
        workspace_id,
        body.goal,
        db,
        llm_config=llm_config,
        auto_approve=body.auto_approve,
        verifier_config=verifier_config,
        selected_node_id=body.selected_node_id,
    )


def list_workspace_logs(workspace_id: str, db) -> list[dict]:
    with db.cursor() as cur:
        cur.execute(
            """
            SELECT l.*, a.name AS agent_name
            FROM agent_logs l
            JOIN agents a ON l.agent_id = a.id
            WHERE l.workspace_id = %s
            ORDER BY l.created_at DESC, l.id DESC
            LIMIT 50
            """,
            (workspace_id,),
        )
        return [dict(row) for row in cur.fetchall()]


async def test_llm(body: LLMTestRequest) -> dict:
    has_groq_key = bool((os.getenv("GROQ_API_KEY") or "").strip())
    fallback_provider = "groq" if has_groq_key else "ollama"
    provider = (body.provider or fallback_provider).strip().lower()
    api_key = (body.api_key or "").strip()
    if not api_key and provider == "groq":
        api_key = (os.getenv("GROQ_API_KEY") or "").strip()
    elif not api_key and provider == "gemini":
        api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    config = {
        "provider": provider,
        "model": (body.model or "").strip(),
        "api_key": api_key,
        "base_url": (body.base_url or "").strip().rstrip("/"),
    }
    try:
        reply = await call_llm("Reply with OK", config=config, timeout=20.0)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {
        "ok": True,
        "provider": config["provider"],
        "model": config["model"] or DEFAULT_MODELS.get(config["provider"], ""),
        "reply": reply.strip()[:80],
    }


async def process_log_decision(
    log_id: int,
    body: LogDecision,
    llm_config: dict,
    db,
    verifier_config: dict | None = None,
) -> dict:
    with db.cursor() as cur:
        cur.execute(
            "SELECT workspace_id, agent_id, approval_status, payload_json FROM agent_logs WHERE id = %s",
            (log_id,),
        )
        log_row = cur.fetchone()
        if log_row is None:
            raise HTTPException(status_code=404, detail="Agent log not found")

        if log_row["approval_status"] != "pending":
            return {
                "status": log_row["approval_status"],
                "log_id": log_id,
                "already_processed": True,
            }

        cur.execute(
            "UPDATE agent_logs SET approval_status = %s, reasoning = CASE WHEN %s <> '' THEN reasoning || ' | User feedback: ' || %s ELSE reasoning END WHERE id = %s AND approval_status = 'pending'",
            (body.decision, body.feedback.strip(), body.feedback.strip(), log_id),
        )
        if cur.rowcount == 0:
            db.rollback()
            return {"status": "already_processed", "log_id": log_id, "already_processed": True}

        cur.execute("UPDATE agents SET status = 'idle' WHERE id = %s", (log_row["agent_id"],))
    db.commit()

    if body.decision == "redirected" and body.feedback.strip():
        redirect_res = await run_agent_harness(
            log_row["workspace_id"],
            f"User redirected previous action with feedback: {body.feedback.strip()}",
            db,
            llm_config=llm_config,
            auto_approve=False,
            verifier_config=verifier_config,
        )
        return {"status": "redirected", "log_id": log_id, "redirect": redirect_res}

    if body.decision == "approved":
        payload = {}
        try:
            payload = json.loads(log_row.get("payload_json") or "{}")
        except Exception:
            payload = {}

        if isinstance(payload, dict) and payload.get("tool"):
            try:
                exec_res = await execute_harness_action(
                    log_row["workspace_id"],
                    payload,
                    db,
                    llm_config=llm_config,
                    verifier_config=verifier_config,
                )
                if exec_res.get("node_id"):
                    with db.cursor() as cur:
                        cur.execute(
                            "UPDATE agent_logs SET node_id = %s WHERE id = %s",
                            (exec_res["node_id"], log_id),
                        )
                    db.commit()
                return {"status": body.decision, "log_id": log_id, "executed": exec_res}
            except Exception as exc:
                with db.cursor() as cur:
                    cur.execute(
                        "UPDATE agent_logs SET approval_status = 'pending' WHERE id = %s",
                        (log_id,),
                    )
                db.commit()
                raise HTTPException(status_code=400, detail=str(exc))

        if log_row["agent_id"] == "agent_coder":
            await execute_experiment_with_debugger(
                log_row["workspace_id"], db, llm_config=llm_config
            )

    return {"status": body.decision, "log_id": log_id}


async def approve_all_pending_logs(
    workspace_id: str,
    llm_config: dict,
    db,
    verifier_config: dict | None = None,
) -> dict:
    """Approve and execute all pending logs in chronological order with shared $ref resolution."""
    with db.cursor() as cur:
        cur.execute(
            """
            SELECT id, agent_id, payload_json
            FROM agent_logs
            WHERE workspace_id = %s AND approval_status = 'pending'
            ORDER BY created_at ASC, id ASC
            """,
            (workspace_id,),
        )
        pending_rows = [dict(r) for r in cur.fetchall()]

    if not pending_rows:
        return {"approved_count": 0, "executed": [], "errors": []}

    ref_map: dict[str, str] = {}
    executed: list[dict] = []
    errors: list[dict] = []

    for row in pending_rows:
        log_id = row["id"]
        payload = {}
        try:
            payload = json.loads(row.get("payload_json") or "{}")
        except Exception:
            payload = {}

        if isinstance(payload, dict) and payload.get("tool"):
            try:
                res = await execute_harness_action(
                    workspace_id,
                    payload,
                    db,
                    llm_config=llm_config,
                    verifier_config=verifier_config,
                    ref_map=ref_map,
                )
                with db.cursor() as cur:
                    cur.execute(
                        "UPDATE agent_logs SET approval_status = 'approved', node_id = COALESCE(%s, node_id) WHERE id = %s AND approval_status = 'pending'",
                        (res.get("node_id"), log_id),
                    )
                db.commit()
                executed.append({"log_id": log_id, **res})
            except Exception as exc:
                db.rollback()
                errors.append({"log_id": log_id, "error": str(exc)})
        elif row["agent_id"] == "agent_coder":
            try:
                await execute_experiment_with_debugger(workspace_id, db, llm_config=llm_config)
                with db.cursor() as cur:
                    cur.execute(
                        "UPDATE agent_logs SET approval_status = 'approved' WHERE id = %s AND approval_status = 'pending'",
                        (log_id,),
                    )
                db.commit()
                executed.append({"log_id": log_id, "tool": "agent_coder"})
            except Exception as exc:
                db.rollback()
                errors.append({"log_id": log_id, "error": str(exc)})
        else:
            with db.cursor() as cur:
                cur.execute(
                    "UPDATE agent_logs SET approval_status = 'approved' WHERE id = %s AND approval_status = 'pending'",
                    (log_id,),
                )
            db.commit()

    with db.cursor() as cur:
        cur.execute("UPDATE agents SET status = 'idle'")
    db.commit()

    await ws_manager.broadcast(
        workspace_id,
        {"event": "graph_updated", "workspace_id": workspace_id, "agent_id": "agent_planner"},
    )
    return {
        "approved_count": len(executed),
        "executed": executed,
        "errors": errors,
    }


async def reject_all_pending_logs(workspace_id: str, db) -> dict:
    """Reject all pending proposed actions for a workspace."""
    with db.cursor() as cur:
        cur.execute(
            """
            UPDATE agent_logs
            SET approval_status = 'rejected'
            WHERE workspace_id = %s AND approval_status = 'pending'
            RETURNING id
            """,
            (workspace_id,),
        )
        rejected_rows = cur.fetchall()
        cur.execute("UPDATE agents SET status = 'idle' WHERE status = 'waiting_approval'")
    db.commit()

    await ws_manager.broadcast(
        workspace_id,
        {"event": "graph_updated", "workspace_id": workspace_id, "agent_id": "agent_planner"},
    )
    return {"rejected_count": len(rejected_rows)}

    return {
        "approved_count": len(pending_rows),
        "executed": executed,
        "errors": errors,
    }


async def fetch_external_url(body: FetchUrlRequest) -> dict:
    try:
        return await fetch_url(body.url)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


async def analyze_workspace_sources(workspace_id: str, llm_config: dict, db) -> dict:
    return await run_reader_and_clusterer(workspace_id, db, llm_config=llm_config)


async def request_reproduction_experiment(workspace_id: str, db) -> dict:
    return await request_experiment_approval(workspace_id, db)


async def run_what_if(workspace_id: str, body: WhatIfRequest, llm_config: dict, db) -> dict:
    return await run_what_if_experiment(
        workspace_id, body.question, db, llm_config=llm_config
    )


async def run_harness(
    workspace_id: str,
    body: HarnessRequest,
    llm_config: dict,
    db,
    verifier_config: dict | None = None,
) -> dict:
    return await run_agent_harness(
        workspace_id,
        body.goal,
        db,
        llm_config=llm_config,
        auto_approve=body.auto_approve,
        verifier_config=verifier_config,
        selected_node_id=body.selected_node_id,
    )


async def upload_pdf_file(file: UploadFile) -> dict:
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Please upload a .pdf file")
    content = await file.read()
    try:
        return extract_pdf_upload(content, file.filename)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not read PDF: {exc}")


def set_agent_paused(agent_id: str, paused: bool, db) -> dict:
    status = "paused" if paused else "idle"
    with db.cursor() as cur:
        cur.execute("UPDATE agents SET status = %s WHERE id = %s RETURNING *", (status, agent_id))
        row = cur.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Agent not found")
    db.commit()
    return dict(row)


async def run_sandbox_experiment(
    workspace_id: str,
    goal: str,
    llm_config: dict,
    db,
    verifier_config: dict | None = None,
) -> dict:
    return await run_general_experiment(
        workspace_id,
        goal,
        db,
        llm_config=llm_config,
        verifier_config=verifier_config,
    )


async def get_next_experiment_suggestions(workspace_id: str, llm_config: dict, db) -> dict:
    return await suggest_next_experiments(workspace_id, db, llm_config=llm_config)


def list_workspace_memory(workspace_id: str, db) -> list[dict]:
    return get_workspace_memory(workspace_id, db)


def _infer_edge_label_fallback(src_type: str, tgt_type: str) -> str:
    pair = (src_type, tgt_type)
    mapping = {
        ("paper", "code"): "implements",
        ("code", "paper"): "implements",
        ("paper", "experiment"): "reproduces",
        ("code", "experiment"): "runs_in",
        ("experiment", "result"): "produced",
        ("experiment", "error_fix"): "fixed_by",
        ("paper", "dataset"): "uses_dataset",
        ("paper", "question"): "addresses",
        ("question", "paper"): "investigated_by",
    }
    return mapping.get(pair, "relates_to")


async def review_manual_edge(
    workspace_id: str,
    body: EdgeReviewRequest,
    llm_config: dict,
    db,
) -> dict:
    with db.cursor() as cur:
        cur.execute(
            "SELECT id, type, title, url, content FROM nodes WHERE workspace_id = %s AND id IN (%s, %s)",
            (workspace_id, body.source_id, body.target_id),
        )
        rows = {r["id"]: dict(r) for r in cur.fetchall()}

    src = rows.get(body.source_id)
    tgt = rows.get(body.target_id)
    if not src or not tgt:
        raise HTTPException(status_code=404, detail="Source or target node not found")

    suggested_label = _infer_edge_label_fallback(src["type"], tgt["type"])
    review = (
        f"Linked {src['type']} '{src['title'][:45]}' to {tgt['type']} '{tgt['title'][:45]}'. "
        f"Approve to apply semantic relation '{suggested_label}'."
    )

    try:
        prompt = f"""A researcher manually connected two nodes in their ResearchGraph workspace. Review the connection scientifically.

Source Node ({src['type']}): {src['title']}
URL: {src.get('url') or 'N/A'}
Content: {(src.get('content') or '')[:500]}

Target Node ({tgt['type']}): {tgt['title']}
URL: {tgt.get('url') or 'N/A'}
Content: {(tgt.get('content') or '')[:500]}

Return ONLY JSON:
{{
  "suggested_label": "short_snake_case_relation (e.g. implements, reproduces, extends, uses_dataset, contradicts, cites)",
  "review": "1-2 sentence technical review explaining how these nodes fit together or what mismatch/follow-up to check."
}}"""
        ai_res = await call_llm_json(prompt, config=llm_config, timeout=25.0)
        if ai_res.get("suggested_label"):
            suggested_label = str(ai_res["suggested_label"]).strip().replace(" ", "_")[:60]
        if ai_res.get("review"):
            review = str(ai_res["review"]).strip()
    except Exception:
        pass

    payload = {
        "tool": "update_edge_review",
        "args": {
            "edge_id": body.edge_id,
            "label": suggested_label,
        },
    }
    with db.cursor() as cur:
        cur.execute(
            """
            INSERT INTO agent_logs (workspace_id, agent_id, node_id, action, reasoning, payload_json, approval_status)
            VALUES (%s, 'agent_clusterer', %s, %s, %s, %s, 'pending')
            RETURNING id
            """,
            (
                workspace_id,
                tgt["id"],
                f"[REVIEW LINK] {src['title'][:28]} --({suggested_label})--> {tgt['title'][:28]}",
                review,
                json.dumps(payload),
            ),
        )
        log_id = cur.fetchone()["id"]
    db.commit()

    await ws_manager.broadcast(
        workspace_id,
        {"event": "graph_updated", "workspace_id": workspace_id, "agent_id": "agent_clusterer"},
    )
    return {"log_id": log_id, "suggested_label": suggested_label, "review": review}


async def auto_connect_new_node(
    workspace_id: str,
    node_id: str,
    body: AutoConnectRequest,
    llm_config: dict,
    db,
) -> dict:
    with db.cursor() as cur:
        cur.execute(
            "SELECT id, type, title, url, content FROM nodes WHERE workspace_id = %s ORDER BY created_at ASC",
            (workspace_id,),
        )
        all_nodes = [dict(r) for r in cur.fetchall()]

    target = next((n for n in all_nodes if n["id"] == node_id), None)
    candidates = [n for n in all_nodes if n["id"] != node_id]
    if not target or not candidates:
        return {"connected": False, "reason": "No existing nodes to connect to."}

    # Prefer connecting to the primary paper or question node by default
    anchor = next(
        (n for n in candidates if n["type"] in ("paper", "question")),
        candidates[0],
    )
    edge_label = _infer_edge_label_fallback(anchor["type"], target["type"])
    reasoning = (
        f"Analyzed new {target['type']} node '{target['title'][:45]}' and proposed linking it "
        f"to '{anchor['title'][:45]}' as '{edge_label}'."
    )

    try:
        cand_summary = [
            {"id": c["id"], "type": c["type"], "title": c["title"], "url": c.get("url") or ""}
            for c in candidates[:10]
        ]
        prompt = f"""A researcher added a new node to ResearchGraph. Pick the best existing node to connect it to and explain why.

New Node ({target['type']}): {target['title']}
URL: {target.get('url') or 'N/A'}
Content: {(target.get('content') or '')[:500]}

Existing Nodes:
{json.dumps(cand_summary, indent=2)}

Return ONLY JSON:
{{
  "connect_to_id": "id of best matching existing node",
  "edge_label": "short_snake_case_label",
  "reasoning": "1-sentence review of how the new resource connects to the workspace."
}}"""
        ai_res = await call_llm_json(prompt, config=llm_config, timeout=25.0)
        matched = next((c for c in candidates if c["id"] == ai_res.get("connect_to_id")), None)
        if matched:
            anchor = matched
        if ai_res.get("edge_label"):
            edge_label = str(ai_res["edge_label"]).strip().replace(" ", "_")[:60]
        if ai_res.get("reasoning"):
            reasoning = str(ai_res["reasoning"]).strip()
    except Exception:
        pass

    payload = {
        "tool": "connect_nodes",
        "args": {
            "source_id": anchor["id"],
            "target_id": target["id"],
            "label": edge_label,
        },
    }

    if body.auto_approve:
        exec_res = await execute_harness_action(workspace_id, payload, db)
        status = "approved"
    else:
        exec_res = None
        status = "pending"

    with db.cursor() as cur:
        cur.execute(
            """
            INSERT INTO agent_logs (workspace_id, agent_id, node_id, action, reasoning, payload_json, approval_status)
            VALUES (%s, 'agent_clusterer', %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                workspace_id,
                target["id"],
                f"[LINK URL NODE] {anchor['title'][:26]} --({edge_label})--> {target['title'][:26]}",
                reasoning,
                json.dumps(payload),
                status,
            ),
        )
        log_id = cur.fetchone()["id"]
    db.commit()

    await ws_manager.broadcast(
        workspace_id,
        {"event": "graph_updated", "workspace_id": workspace_id, "agent_id": "agent_clusterer"},
    )
    return {
        "connected": body.auto_approve,
        "status": status,
        "log_id": log_id,
        "anchor_id": anchor["id"],
        "edge_label": edge_label,
        "reasoning": reasoning,
        "executed": exec_res,
    }
