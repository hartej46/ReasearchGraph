import asyncio
import json
import mimetypes
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel

from controllers.agent_controller import extract_llm_config, extract_verifier_config
from controllers.auth_controller import get_optional_user
from core.db import get_db
from core.llm import call_llm
from services import project_sandbox
from services.paper_scaffold import (
    META_FILENAME,
    _extract_json_object,
    _normalize_files,
    generate_paper_sandbox,
    load_paper_sandbox_meta,
    run_paper_autopilot,
    run_verify_and_fix_loop_on_sandbox,
)
from services.sandbox_runs import (
    DAILY_RUN_QUOTA,
    compute_unified_diff,
    get_workspace_usage_summary,
    list_sandbox_runs,
    record_sandbox_run,
)

router = APIRouter(prefix="/workspaces/{workspace_id}/sandbox", tags=["sandbox"])


class ScaffoldRequest(BaseModel):
    paper_title: str = ""
    paper_content: str = ""
    paper_url: str = ""
    node_id: str | None = None
    sandbox_node_id: str | None = None
    auto_verify: bool = True


class AutopilotRequest(BaseModel):
    node_id: str


class SandboxFileWriteRequest(BaseModel):
    path: str
    content: str
    sandbox_node_id: str | None = None


class SandboxFileRenameRequest(BaseModel):
    old_path: str
    new_path: str
    sandbox_node_id: str | None = None


class SandboxRunRequest(BaseModel):
    entry_file: str = "main.py"
    timeout: int = 30
    sandbox_node_id: str | None = None


class SandboxTweakRequest(BaseModel):
    path: str
    current_code: str
    instruction: str
    last_stdout: str = ""
    last_stderr: str = ""
    sandbox_node_id: str | None = None


class SandboxVerifyLoopRequest(BaseModel):
    sandbox_node_id: str | None = None
    max_rounds: int = 3


def require_sandbox_access(workspace_id: str, current_user: dict | None, db, *, write: bool = False) -> dict | None:
    """Enforce multi-tenant workspace ownership & collaborator permissions on sandbox endpoints."""
    with db.cursor() as cur:
        cur.execute(
            """
            SELECT w.id, w.user_id, u.email AS owner_email
            FROM workspaces w
            LEFT JOIN users u ON w.user_id = u.id
            WHERE w.id = %s
            """,
            (workspace_id,),
        )
        ws = cur.fetchone()

    if ws is None:
        raise HTTPException(status_code=404, detail="Workspace not found")

    owner_id = ws.get("user_id")
    owner_email = (ws.get("owner_email") or "").strip().lower()

    # Preserve seamless demo / anonymous scratchpad access while locking private user workspaces
    if not owner_id or owner_email == "demo@researchgraph.ai":
        return current_user

    if current_user is None:
        raise HTTPException(status_code=401, detail="Authentication required to access this workspace sandbox")

    if current_user.get("id") == owner_id:
        return current_user

    with db.cursor() as cur:
        cur.execute(
            """
            SELECT role
            FROM workspace_collaborators
            WHERE workspace_id = %s AND LOWER(user_email) = LOWER(%s)
            """,
            (workspace_id, current_user.get("email") or ""),
        )
        collab = cur.fetchone()

    if collab is None:
        raise HTTPException(status_code=403, detail="You do not have access to this workspace sandbox")

    if write and collab.get("role") != "editor":
        raise HTTPException(status_code=403, detail="Editor permission required to modify or execute this sandbox")

    return current_user


def _enforce_run_quota(workspace_id: str, db) -> None:
    summary = get_workspace_usage_summary(db, workspace_id)
    if summary["runs_today"] >= DAILY_RUN_QUOTA:
        raise HTTPException(
            status_code=429,
            detail=f"Daily sandbox execution quota reached ({DAILY_RUN_QUOTA} runs/day).",
        )


def _enforce_disk_quota(scope: str, incoming_bytes: int) -> None:
    usage = project_sandbox.get_disk_usage(scope)
    if incoming_bytes > project_sandbox.MAX_UPLOAD_FILE_BYTES:
        raise HTTPException(status_code=413, detail="File exceeds 10 MB single-file upload limit.")
    if usage["disk_bytes"] + incoming_bytes > usage["quota_bytes"]:
        raise HTTPException(status_code=413, detail="Workspace sandbox storage quota (50 MB) exceeded.")


def _sse_line(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "X-Accel-Buffering": "no",
    "Connection": "keep-alive",
}


@router.post("/scaffold")
async def scaffold_sandbox(
    workspace_id: str,
    body: ScaffoldRequest,
    llm_config: dict = Depends(extract_llm_config),
    verifier_config: dict | None = Depends(extract_verifier_config),
    current_user: dict | None = Depends(get_optional_user),
    db=Depends(get_db),
):
    require_sandbox_access(workspace_id, current_user, db, write=True)
    paper_title = (body.paper_title or "").strip()
    paper_content = (body.paper_content or "").strip()
    paper_url = (body.paper_url or "").strip()

    if body.node_id:
        with db.cursor() as cur:
            cur.execute(
                "SELECT title, url, content FROM nodes WHERE id = %s AND workspace_id = %s",
                (body.node_id, workspace_id),
            )
            node = cur.fetchone()
        if node is None:
            if not paper_title and not paper_url:
                raise HTTPException(status_code=404, detail="Paper node not found")
        else:
            if not paper_title:
                paper_title = (node.get("title") or "").strip()
            if not paper_content:
                paper_content = (node.get("content") or "").strip()
            if not paper_url:
                paper_url = (node.get("url") or "").strip()

    if not paper_title and not paper_url:
        raise HTTPException(
            status_code=400,
            detail="Provide paper_title, paper_url, or a valid node_id.",
        )

    try:
        scope = project_sandbox.resolve_scope_id(workspace_id, body.sandbox_node_id)
        result = await generate_paper_sandbox(
            workspace_id=workspace_id,
            paper_title=paper_title,
            paper_content=paper_content,
            paper_url=paper_url,
            llm_config=llm_config,
            db=db,
            auto_verify=body.auto_verify,
            sandbox_id=scope,
            verifier_config=verifier_config,
            sandbox_node_id=body.sandbox_node_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    return {
        "meta": {
            "paper_title": result["paper_title"],
            "paper_url": result.get("paper_url", ""),
            "summary": result["summary"],
            "references": result["references"],
            "tasks": result["tasks"],
            "verification": result.get("verification"),
        },
        "files": [f for f in result["files"] if f != META_FILENAME],
    }


@router.post("/autopilot")
async def paper_autopilot_endpoint(
    workspace_id: str,
    body: AutopilotRequest,
    llm_config: dict = Depends(extract_llm_config),
    verifier_config: dict | None = Depends(extract_verifier_config),
    current_user: dict | None = Depends(get_optional_user),
    db=Depends(get_db),
):
    require_sandbox_access(workspace_id, current_user, db, write=True)
    _enforce_run_quota(workspace_id, db)
    try:
        return await run_paper_autopilot(
            workspace_id=workspace_id,
            paper_node_id=body.node_id,
            db=db,
            llm_config=llm_config,
            verifier_config=verifier_config,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/verify-loop")
async def verify_sandbox_loop_endpoint(
    workspace_id: str,
    body: SandboxVerifyLoopRequest,
    llm_config: dict = Depends(extract_llm_config),
    verifier_config: dict | None = Depends(extract_verifier_config),
    current_user: dict | None = Depends(get_optional_user),
    db=Depends(get_db),
):
    require_sandbox_access(workspace_id, current_user, db, write=True)
    _enforce_run_quota(workspace_id, db)
    try:
        return await run_verify_and_fix_loop_on_sandbox(
            workspace_id=workspace_id,
            sandbox_node_id=body.sandbox_node_id,
            db=db,
            llm_config=llm_config,
            verifier_config=verifier_config,
            max_repairs=max(1, min(5, int(body.max_rounds or 3))),
            user_id=current_user.get("id") if current_user else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/verify-loop/stream")
async def verify_sandbox_loop_stream_endpoint(
    workspace_id: str,
    body: SandboxVerifyLoopRequest,
    llm_config: dict = Depends(extract_llm_config),
    verifier_config: dict | None = Depends(extract_verifier_config),
    current_user: dict | None = Depends(get_optional_user),
    db=Depends(get_db),
):
    """Stream real-time round/verifier/patch events during two-agent verification."""
    require_sandbox_access(workspace_id, current_user, db, write=True)
    _enforce_run_quota(workspace_id, db)
    queue: asyncio.Queue = asyncio.Queue()

    async def _push(ev: dict) -> None:
        await queue.put(ev)

    async def _worker() -> None:
        try:
            result = await run_verify_and_fix_loop_on_sandbox(
                workspace_id=workspace_id,
                sandbox_node_id=body.sandbox_node_id,
                db=db,
                llm_config=llm_config,
                verifier_config=verifier_config,
                max_repairs=max(1, min(5, int(body.max_rounds or 3))),
                on_event=_push,
                user_id=current_user.get("id") if current_user else None,
            )
            await queue.put({"event": "done", "result": result})
        except Exception as exc:
            await queue.put({"event": "error", "detail": str(exc)})
        finally:
            await queue.put(None)

    async def _gen():
        task = asyncio.create_task(_worker())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield _sse_line(item)
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(_gen(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.post("/install")
def install_sandbox_dependencies(
    workspace_id: str,
    sandbox_node_id: str | None = Query(default=None),
    current_user: dict | None = Depends(get_optional_user),
    db=Depends(get_db),
):
    require_sandbox_access(workspace_id, current_user, db, write=True)
    try:
        scope = project_sandbox.resolve_scope_id(workspace_id, sandbox_node_id)
        return project_sandbox.install_requirements(scope)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/state")
def get_sandbox_state(
    workspace_id: str,
    sandbox_node_id: str | None = Query(default=None),
    current_user: dict | None = Depends(get_optional_user),
    db=Depends(get_db),
):
    require_sandbox_access(workspace_id, current_user, db, write=False)
    try:
        scope = project_sandbox.resolve_scope_id(workspace_id, sandbox_node_id)
        ws_dir = project_sandbox.get_workspace_dir(scope, create=False)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    usage = get_workspace_usage_summary(db, workspace_id, sandbox_node_id)
    runs = list_sandbox_runs(db, workspace_id, sandbox_node_id=sandbox_node_id, limit=25)

    if not ws_dir.exists():
        return {
            "meta": None,
            "files": [],
            "artifacts": [],
            "dependencies": {
                "has_requirements": False,
                "installed": [],
                "missing": [],
                "venv": False,
            },
            "usage": usage,
            "runs": runs,
        }

    meta = load_paper_sandbox_meta(scope)
    files = [
        f
        for f in project_sandbox.list_files(scope)
        if f != META_FILENAME
    ]
    dependencies = project_sandbox.check_dependencies(scope)
    artifacts = project_sandbox.list_artifact_files(scope)
    return {
        "meta": meta,
        "files": files,
        "artifacts": artifacts,
        "dependencies": dependencies,
        "usage": usage,
        "runs": runs,
    }


@router.get("/runs")
def get_sandbox_runs(
    workspace_id: str,
    sandbox_node_id: str | None = Query(default=None),
    limit: int = Query(default=30, ge=1, le=100),
    current_user: dict | None = Depends(get_optional_user),
    db=Depends(get_db),
):
    require_sandbox_access(workspace_id, current_user, db, write=False)
    return {"runs": list_sandbox_runs(db, workspace_id, sandbox_node_id=sandbox_node_id, limit=limit)}


@router.get("/usage")
def get_sandbox_usage(
    workspace_id: str,
    sandbox_node_id: str | None = Query(default=None),
    current_user: dict | None = Depends(get_optional_user),
    db=Depends(get_db),
):
    require_sandbox_access(workspace_id, current_user, db, write=False)
    return get_workspace_usage_summary(db, workspace_id, sandbox_node_id)


@router.get("/file")
def read_sandbox_file(
    workspace_id: str,
    path: str = Query(..., min_length=1),
    sandbox_node_id: str | None = Query(default=None),
    current_user: dict | None = Depends(get_optional_user),
    db=Depends(get_db),
):
    require_sandbox_access(workspace_id, current_user, db, write=False)
    try:
        scope = project_sandbox.resolve_scope_id(workspace_id, sandbox_node_id)
        content = project_sandbox.read_file(scope, path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"path": path, "content": content}


@router.put("/file")
def write_sandbox_file(
    workspace_id: str,
    body: SandboxFileWriteRequest,
    current_user: dict | None = Depends(get_optional_user),
    db=Depends(get_db),
):
    require_sandbox_access(workspace_id, current_user, db, write=True)
    try:
        scope = project_sandbox.resolve_scope_id(workspace_id, body.sandbox_node_id)
        _enforce_disk_quota(scope, len((body.content or "").encode("utf-8")))
        saved = project_sandbox.write_file(scope, body.path, body.content)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"saved": True, "path": saved["path"]}


@router.delete("/file")
def delete_sandbox_file(
    workspace_id: str,
    path: str = Query(..., min_length=1),
    sandbox_node_id: str | None = Query(default=None),
    current_user: dict | None = Depends(get_optional_user),
    db=Depends(get_db),
):
    require_sandbox_access(workspace_id, current_user, db, write=True)
    if path in ("upstream_context.json", META_FILENAME):
        raise HTTPException(status_code=400, detail=f"Protected system file cannot be deleted: {path}")
    try:
        scope = project_sandbox.resolve_scope_id(workspace_id, sandbox_node_id)
        return project_sandbox.delete_file(scope, path)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/file/rename")
def rename_sandbox_file(
    workspace_id: str,
    body: SandboxFileRenameRequest,
    current_user: dict | None = Depends(get_optional_user),
    db=Depends(get_db),
):
    require_sandbox_access(workspace_id, current_user, db, write=True)
    try:
        scope = project_sandbox.resolve_scope_id(workspace_id, body.sandbox_node_id)
        return project_sandbox.rename_file(scope, body.old_path, body.new_path)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/upload")
async def upload_sandbox_file(
    workspace_id: str,
    file: UploadFile = File(...),
    sandbox_node_id: str | None = Form(default=None),
    target_path: str | None = Form(default=None),
    current_user: dict | None = Depends(get_optional_user),
    db=Depends(get_db),
):
    require_sandbox_access(workspace_id, current_user, db, write=True)
    raw_bytes = await file.read()
    scope = project_sandbox.resolve_scope_id(workspace_id, sandbox_node_id)
    _enforce_disk_quota(scope, len(raw_bytes))

    rel = (target_path or file.filename or "dataset.txt").strip().lstrip("/")
    if not rel:
        raise HTTPException(status_code=400, detail="Valid filename is required")
    try:
        base, dst = project_sandbox._resolve_safe_path(scope, rel, create_root=True)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(raw_bytes)
        rel_posix = dst.relative_to(base).as_posix()
        return {"uploaded": True, "path": rel_posix, "bytes": len(raw_bytes)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/artifact")
def get_sandbox_artifact(
    workspace_id: str,
    path: str = Query(..., min_length=1),
    sandbox_node_id: str | None = Query(default=None),
    current_user: dict | None = Depends(get_optional_user),
    db=Depends(get_db),
):
    require_sandbox_access(workspace_id, current_user, db, write=False)
    try:
        scope = project_sandbox.resolve_scope_id(workspace_id, sandbox_node_id)
        _, target = project_sandbox._resolve_safe_path(scope, path, create_root=False)
        if not target.is_file():
            raise HTTPException(status_code=404, detail=f"Artifact not found: {path}")
        if target.suffix.lower() not in project_sandbox.IMAGE_ARTIFACT_EXTS:
            raise HTTPException(status_code=400, detail="Unsupported artifact type")
        media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        return Response(content=target.read_bytes(), media_type=media_type)
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/export.zip")
def export_sandbox_zip(
    workspace_id: str,
    sandbox_node_id: str | None = Query(default=None),
    current_user: dict | None = Depends(get_optional_user),
    db=Depends(get_db),
):
    require_sandbox_access(workspace_id, current_user, db, write=False)
    try:
        scope = project_sandbox.resolve_scope_id(workspace_id, sandbox_node_id)
        payload = project_sandbox.create_zip_bytes(scope)
        filename = f"sandbox_{(sandbox_node_id or workspace_id)[:12]}.zip"
        return Response(
            content=payload,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.patch("/tasks/{task_id}")
def toggle_sandbox_task(
    workspace_id: str,
    task_id: str,
    sandbox_node_id: str | None = Query(default=None),
    current_user: dict | None = Depends(get_optional_user),
    db=Depends(get_db),
):
    require_sandbox_access(workspace_id, current_user, db, write=True)
    try:
        scope = project_sandbox.resolve_scope_id(workspace_id, sandbox_node_id)
        meta = load_paper_sandbox_meta(scope)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if not meta or not isinstance(meta.get("tasks"), list):
        raise HTTPException(status_code=404, detail="Sandbox metadata not found")

    matched = None
    for task in meta["tasks"]:
        if isinstance(task, dict) and str(task.get("id")) == task_id:
            task["completed"] = not bool(task.get("completed", False))
            matched = task
            break

    if matched is None:
        raise HTTPException(status_code=404, detail=f"Task '{task_id}' not found")

    project_sandbox.write_file(
        scope,
        META_FILENAME,
        json.dumps(meta, indent=2),
    )
    return {"tasks": meta["tasks"]}


@router.post("/run")
def run_sandbox_entry(
    workspace_id: str,
    body: SandboxRunRequest,
    current_user: dict | None = Depends(get_optional_user),
    db=Depends(get_db),
):
    require_sandbox_access(workspace_id, current_user, db, write=True)
    _enforce_run_quota(workspace_id, db)
    try:
        scope = project_sandbox.resolve_scope_id(workspace_id, body.sandbox_node_id)
        res = project_sandbox.run_script(
            scope,
            entry_file=body.entry_file,
            timeout=body.timeout,
        )
        run_record = record_sandbox_run(
            db,
            workspace_id=workspace_id,
            sandbox_node_id=body.sandbox_node_id,
            user_id=current_user.get("id") if current_user else None,
            entry_file=body.entry_file,
            status="completed" if res.get("exit_code") == 0 else "failed",
            exit_code=res.get("exit_code"),
            duration_ms=res.get("duration_ms") or 0,
            stdout=res.get("stdout") or "",
            stderr=res.get("stderr") or "",
            artifacts=res.get("artifacts") or [],
        )
        return {**res, "run_id": run_record["id"], "metrics": run_record["metrics"]}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/run/stream")
async def run_sandbox_stream_endpoint(
    workspace_id: str,
    body: SandboxRunRequest,
    current_user: dict | None = Depends(get_optional_user),
    db=Depends(get_db),
):
    """Stream live stdout/stderr chunks over SSE while recording run history & metrics."""
    require_sandbox_access(workspace_id, current_user, db, write=True)
    _enforce_run_quota(workspace_id, db)
    scope = project_sandbox.resolve_scope_id(workspace_id, body.sandbox_node_id)
    run_id = uuid.uuid4().hex

    # Verify target exists before starting stream
    _, target = project_sandbox._resolve_safe_path(scope, body.entry_file, create_root=True)
    if not target.is_file():
        raise HTTPException(status_code=404, detail=f"Entry file not found: {body.entry_file}")

    async def _gen():
        try:
            async for ev in project_sandbox.run_script_stream(
                scope,
                entry_file=body.entry_file,
                timeout=body.timeout,
                run_id=run_id,
            ):
                if ev.get("event") == "done":
                    status = (
                        "cancelled"
                        if ev.get("cancelled")
                        else "timeout"
                        if ev.get("timed_out")
                        else "completed"
                        if ev.get("exit_code") == 0
                        else "failed"
                    )
                    rec = record_sandbox_run(
                        db,
                        run_id=run_id,
                        workspace_id=workspace_id,
                        sandbox_node_id=body.sandbox_node_id,
                        user_id=current_user.get("id") if current_user else None,
                        entry_file=body.entry_file,
                        status=status,
                        exit_code=ev.get("exit_code"),
                        duration_ms=ev.get("duration_ms") or 0,
                        stdout=ev.get("stdout") or "",
                        stderr=ev.get("stderr") or "",
                        artifacts=ev.get("artifacts") or [],
                    )
                    ev["metrics"] = rec["metrics"]
                yield _sse_line(ev)
        except Exception as exc:
            yield _sse_line({"event": "error", "detail": str(exc)})

    return StreamingResponse(_gen(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.post("/run/{run_id}/stop")
def stop_sandbox_run(
    workspace_id: str,
    run_id: str,
    current_user: dict | None = Depends(get_optional_user),
    db=Depends(get_db),
):
    require_sandbox_access(workspace_id, current_user, db, write=True)
    stopped = project_sandbox.cancel_run(run_id)
    return {"run_id": run_id, "stopped": stopped}


@router.post("/tweak")
async def tweak_sandbox_code(
    workspace_id: str,
    body: SandboxTweakRequest,
    llm_config: dict = Depends(extract_llm_config),
    current_user: dict | None = Depends(get_optional_user),
    db=Depends(get_db),
):
    require_sandbox_access(workspace_id, current_user, db, write=True)
    if not body.instruction.strip():
        raise HTTPException(status_code=400, detail="Instruction is required.")

    scope = project_sandbox.resolve_scope_id(workspace_id, body.sandbox_node_id)
    project_context = {}
    try:
        for fname in project_sandbox.list_files(scope):
            if fname == META_FILENAME or fname == body.path:
                continue
            try:
                project_context[fname] = project_sandbox.read_file(scope, fname)[:2500]
            except Exception:
                continue
    except Exception:
        pass

    meta = load_paper_sandbox_meta(scope) or {}
    terminal_block = ""
    if body.last_stderr.strip() or body.last_stdout.strip():
        terminal_block = (
            f"\nRecent Terminal Output:\n"
            f"STDOUT:\n{body.last_stdout.strip()[-1200:]}\n"
            f"STDERR:\n{body.last_stderr.strip()[-1500:]}\n"
        )

    system_prompt = (
        "You are a human-in-the-loop ML pair programmer. Given the full multi-file "
        "sandbox project, recent terminal output, and the researcher's instruction, "
        "propose clean, complete, runnable edits and return ONLY strict JSON."
    )
    prompt = f"""Paper Context: {meta.get('paper_title', 'Research Sandbox')} — {meta.get('summary', '')}
Target Active File: {body.path}
Researcher Instruction: "{body.instruction.strip()}"

Active File Content ({body.path}):
```
{body.current_code}
```

Other Project Files in Sandbox:
{json.dumps(project_context, indent=2) if project_context else "None"}
{terminal_block}
Return ONLY a strict JSON object with these exact keys:
{{
  "explanation": "1-2 concise sentences explaining what you changed and why",
  "proposed_code": "the complete updated content of {body.path}",
  "proposed_files": [
    {{ "path": "{body.path}", "content": "complete updated content" }}
  ]
}}
Include additional entries in "proposed_files" ONLY if another file (such as config.py or requirements.txt) also needs a synchronized edit."""

    try:
        raw_reply = await call_llm(
            prompt,
            system_prompt=system_prompt,
            config=llm_config,
            timeout=90.0,
            json_mode=True,
        )
        parsed = _extract_json_object(raw_reply)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    proposed_files = _normalize_files(parsed.get("proposed_files"))
    proposed_code = parsed.get("proposed_code")
    if (not isinstance(proposed_code, str) or not proposed_code.strip()) and proposed_files:
        match = next((f["content"] for f in proposed_files if f["path"] == body.path), None)
        proposed_code = match or proposed_files[0]["content"]

    if not isinstance(proposed_code, str) or not proposed_code.strip():
        raise HTTPException(
            status_code=400,
            detail="LLM response did not include proposed_code.",
        )

    if not proposed_files:
        proposed_files = [{"path": body.path, "content": proposed_code}]

    return {
        "explanation": str(parsed.get("explanation") or "Applied requested code tweak.").strip(),
        "proposed_code": proposed_code,
        "proposed_files": proposed_files,
        "diff": compute_unified_diff(body.current_code, proposed_code, body.path),
    }
