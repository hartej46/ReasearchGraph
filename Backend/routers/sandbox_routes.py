import json

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from controllers.agent_controller import extract_llm_config, extract_verifier_config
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


@router.post("/scaffold")
async def scaffold_sandbox(
    workspace_id: str,
    body: ScaffoldRequest,
    llm_config: dict = Depends(extract_llm_config),
    verifier_config: dict | None = Depends(extract_verifier_config),
    db=Depends(get_db),
):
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
            raise HTTPException(status_code=404, detail="Paper node not found")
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
    db=Depends(get_db),
):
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


@router.post("/install")
def install_sandbox_dependencies(
    workspace_id: str,
    sandbox_node_id: str | None = Query(default=None),
):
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
):
    try:
        scope = project_sandbox.resolve_scope_id(workspace_id, sandbox_node_id)
        ws_dir = project_sandbox.get_workspace_dir(scope, create=False)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if not ws_dir.exists():
        return {
            "meta": None,
            "files": [],
            "dependencies": {
                "has_requirements": False,
                "installed": [],
                "missing": [],
                "venv": False,
            },
        }

    meta = load_paper_sandbox_meta(scope)
    files = [
        f
        for f in project_sandbox.list_files(scope)
        if f != META_FILENAME
    ]
    dependencies = project_sandbox.check_dependencies(scope)
    return {
        "meta": meta,
        "files": files,
        "dependencies": dependencies,
    }


@router.get("/file")
def read_sandbox_file(
    workspace_id: str,
    path: str = Query(..., min_length=1),
    sandbox_node_id: str | None = Query(default=None),
):
    try:
        scope = project_sandbox.resolve_scope_id(workspace_id, sandbox_node_id)
        content = project_sandbox.read_file(scope, path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"path": path, "content": content}


@router.put("/file")
def write_sandbox_file(workspace_id: str, body: SandboxFileWriteRequest):
    try:
        scope = project_sandbox.resolve_scope_id(workspace_id, body.sandbox_node_id)
        saved = project_sandbox.write_file(scope, body.path, body.content)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"saved": True, "path": saved["path"]}


@router.patch("/tasks/{task_id}")
def toggle_sandbox_task(
    workspace_id: str,
    task_id: str,
    sandbox_node_id: str | None = Query(default=None),
):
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
def run_sandbox_entry(workspace_id: str, body: SandboxRunRequest):
    try:
        scope = project_sandbox.resolve_scope_id(workspace_id, body.sandbox_node_id)
        return project_sandbox.run_script(
            scope,
            entry_file=body.entry_file,
            timeout=body.timeout,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/tweak")
async def tweak_sandbox_code(
    workspace_id: str,
    body: SandboxTweakRequest,
    llm_config: dict = Depends(extract_llm_config),
):
    if not body.instruction.strip():
        raise HTTPException(status_code=400, detail="Instruction is required.")

    scope = project_sandbox.resolve_scope_id(workspace_id, body.sandbox_node_id)
    # Gather full multi-file project context so edits stay consistent across imports/configs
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
    }
