import difflib
import json
import uuid

from services import project_sandbox

DAILY_RUN_QUOTA = 200
MAX_DIFF_LINES = 240


def extract_json_metrics(stdout: str) -> dict:
    """Extract the most informative JSON dict of scalar metrics printed to stdout."""
    lines = [ln.strip() for ln in (stdout or "").splitlines() if ln.strip()]
    for line in reversed(lines):
        if not (line.startswith("{") and line.endswith("}")):
            continue
        try:
            parsed = json.loads(line)
        except Exception:
            continue
        if isinstance(parsed, dict):
            scalars = {}
            for k, v in parsed.items():
                if isinstance(v, (int, float, bool, str)):
                    scalars[str(k)] = v
            if scalars:
                return scalars
    return {}


def compute_unified_diff(before: str, after: str, filename: str = "main.py") -> str:
    """Compute a concise unified diff between before and after file versions."""
    before_lines = (before or "").splitlines(keepends=True)
    after_lines = (after or "").splitlines(keepends=True)
    diff_lines = list(
        difflib.unified_diff(
            before_lines,
            after_lines,
            fromfile=f"a/{filename}",
            tofile=f"b/{filename}",
            n=2,
        )
    )
    if len(diff_lines) > MAX_DIFF_LINES:
        diff_lines = diff_lines[:MAX_DIFF_LINES] + [f"\n... ({len(diff_lines) - MAX_DIFF_LINES} more diff lines)\n"]
    return "".join(diff_lines)


def record_sandbox_run(
    db,
    *,
    run_id: str | None = None,
    workspace_id: str,
    sandbox_node_id: str | None = None,
    user_id: str | None = None,
    entry_file: str = "main.py",
    status: str = "completed",
    exit_code: int | None = None,
    duration_ms: int = 0,
    stdout: str = "",
    stderr: str = "",
    verdict: str = "",
    rounds: int = 0,
    artifacts: list[str] | None = None,
) -> dict:
    """Persist execution run history + metrics snapshot + usage metering event."""
    rid = run_id or uuid.uuid4().hex
    metrics = extract_json_metrics(stdout)
    artifact_list = artifacts or []

    if db is not None and workspace_id:
        try:
            with db.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO sandbox_runs (
                        id, workspace_id, sandbox_node_id, user_id, entry_file, status,
                        exit_code, duration_ms, stdout, stderr, metrics_json, verdict, rounds, artifacts_json
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (id) DO UPDATE SET
                        status = EXCLUDED.status,
                        exit_code = EXCLUDED.exit_code,
                        duration_ms = EXCLUDED.duration_ms,
                        stdout = EXCLUDED.stdout,
                        stderr = EXCLUDED.stderr,
                        metrics_json = EXCLUDED.metrics_json,
                        verdict = EXCLUDED.verdict,
                        rounds = EXCLUDED.rounds,
                        artifacts_json = EXCLUDED.artifacts_json
                    """,
                    (
                        rid,
                        workspace_id,
                        sandbox_node_id,
                        user_id,
                        entry_file,
                        status,
                        exit_code,
                        int(duration_ms or 0),
                        (stdout or "")[-6000:],
                        (stderr or "")[-3000:],
                        json.dumps(metrics),
                        verdict or "",
                        int(rounds or 0),
                        json.dumps(artifact_list),
                    ),
                )
                cur.execute(
                    """
                    INSERT INTO usage_events (workspace_id, user_id, kind, amount, meta_json)
                    VALUES (%s, %s, 'sandbox_run_ms', %s, %s)
                    """,
                    (
                        workspace_id,
                        user_id,
                        float(duration_ms or 0),
                        json.dumps({"run_id": rid, "entry_file": entry_file, "exit_code": exit_code}),
                    ),
                )
            db.commit()
        except Exception:
            try:
                db.rollback()
            except Exception:
                pass

    return {
        "id": rid,
        "workspace_id": workspace_id,
        "sandbox_node_id": sandbox_node_id,
        "entry_file": entry_file,
        "status": status,
        "exit_code": exit_code,
        "duration_ms": int(duration_ms or 0),
        "metrics": metrics,
        "verdict": verdict or "",
        "rounds": int(rounds or 0),
        "artifacts": artifact_list,
    }


def list_sandbox_runs(db, workspace_id: str, sandbox_node_id: str | None = None, limit: int = 30) -> list[dict]:
    if db is None or not workspace_id:
        return []
    with db.cursor() as cur:
        if sandbox_node_id:
            cur.execute(
                """
                SELECT id, workspace_id, sandbox_node_id, entry_file, status, exit_code,
                       duration_ms, stdout, stderr, metrics_json, verdict, rounds, artifacts_json, created_at
                FROM sandbox_runs
                WHERE workspace_id = %s AND sandbox_node_id = %s
                ORDER BY created_at DESC
                LIMIT %s
                """,
                (workspace_id, sandbox_node_id, limit),
            )
        else:
            cur.execute(
                """
                SELECT id, workspace_id, sandbox_node_id, entry_file, status, exit_code,
                       duration_ms, stdout, stderr, metrics_json, verdict, rounds, artifacts_json, created_at
                FROM sandbox_runs
                WHERE workspace_id = %s
                ORDER BY created_at DESC
                LIMIT %s
                """,
                (workspace_id, limit),
            )
        rows = cur.fetchall()

    items: list[dict] = []
    for row in rows:
        try:
            metrics = json.loads(row.get("metrics_json") or "{}")
        except Exception:
            metrics = {}
        try:
            artifacts = json.loads(row.get("artifacts_json") or "[]")
        except Exception:
            artifacts = []
        items.append(
            {
                "id": row["id"],
                "workspace_id": row["workspace_id"],
                "sandbox_node_id": row["sandbox_node_id"],
                "entry_file": row["entry_file"],
                "status": row["status"],
                "exit_code": row["exit_code"],
                "duration_ms": row["duration_ms"],
                "stdout": row["stdout"],
                "stderr": row["stderr"],
                "metrics": metrics,
                "verdict": row["verdict"],
                "rounds": row["rounds"],
                "artifacts": artifacts,
                "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
            }
        )
    return items


def get_workspace_usage_summary(db, workspace_id: str, sandbox_node_id: str | None = None) -> dict:
    scope = project_sandbox.resolve_scope_id(workspace_id, sandbox_node_id)
    disk = project_sandbox.get_disk_usage(scope)
    runs_today = 0
    total_compute_ms = 0
    total_runs = 0
    if db is not None:
        with db.cursor() as cur:
            cur.execute(
                """
                SELECT
                    COUNT(*) AS total_runs,
                    COUNT(*) FILTER (WHERE created_at >= CURRENT_DATE) AS runs_today,
                    COALESCE(SUM(duration_ms), 0) AS total_ms
                FROM sandbox_runs
                WHERE workspace_id = %s
                """,
                (workspace_id,),
            )
            row = cur.fetchone() or {}
            total_runs = int(row.get("total_runs") or 0)
            runs_today = int(row.get("runs_today") or 0)
            total_compute_ms = int(row.get("total_ms") or 0)

    return {
        "workspace_id": workspace_id,
        "sandbox_node_id": sandbox_node_id,
        "disk_bytes": disk["disk_bytes"],
        "disk_quota_bytes": disk["quota_bytes"],
        "file_count": disk["file_count"],
        "total_runs": total_runs,
        "runs_today": runs_today,
        "daily_run_quota": DAILY_RUN_QUOTA,
        "total_compute_ms": total_compute_ms,
    }
