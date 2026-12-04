import asyncio
import importlib.util
import io
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid
import zipfile
from pathlib import Path

SANDBOXES_ROOT = Path(__file__).resolve().parent.parent / "sandboxes"
MAX_SANDBOX_DISK_BYTES = 50 * 1024 * 1024
MAX_UPLOAD_FILE_BYTES = 10 * 1024 * 1024
IMAGE_ARTIFACT_EXTS = {".png", ".jpg", ".jpeg", ".svg", ".webp"}

# Registry of live streaming subprocesses keyed by run_id -> {proc, pgid, scope_id, cancelled}
_ACTIVE_RUNS: dict[str, dict] = {}

_IMPORT_ALIASES = {
    "scikit-learn": "sklearn",
    "python-dotenv": "dotenv",
    "pyyaml": "yaml",
    "pillow": "PIL",
    "beautifulsoup4": "bs4",
    "opencv-python": "cv2",
    "psycopg2-binary": "psycopg2",
}


def resolve_scope_id(workspace_id: str, scope_node_id: str | None = None) -> str:
    clean_ws = (workspace_id or "").strip()
    clean_node = (scope_node_id or "").strip()
    if not clean_node:
        return clean_ws
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", clean_node):
        raise ValueError("Invalid sandbox scope id")
    return f"{clean_ws}__{clean_node}"


def get_workspace_dir(workspace_id: str, create: bool = True) -> Path:
    clean_id = (workspace_id or "").strip()
    if (
        not clean_id
        or "\x00" in clean_id
        or "/" in clean_id
        or "\\" in clean_id
        or clean_id in (".", "..")
        or ".." in clean_id
    ):
        raise ValueError("Invalid workspace_id")

    root = SANDBOXES_ROOT.resolve()
    ws_dir = (root / clean_id).resolve()
    if not ws_dir.is_relative_to(root) or ws_dir == root:
        raise ValueError("Invalid workspace_id path")

    if create:
        ws_dir.mkdir(parents=True, exist_ok=True)
    return ws_dir


def _resolve_safe_path(
    workspace_id: str,
    rel_path: str,
    *,
    create_root: bool = True,
) -> tuple[Path, Path]:
    if not isinstance(rel_path, str) or not rel_path.strip() or "\x00" in rel_path:
        raise ValueError("Invalid relative file path")

    raw = rel_path.strip().replace("\\", "/")
    candidate = Path(raw)
    if candidate.is_absolute() or raw.startswith("/") or ".." in candidate.parts:
        raise ValueError("Directory traversal is not permitted")

    base = get_workspace_dir(workspace_id, create=create_root)
    target = (base / candidate).resolve()
    if not target.is_relative_to(base) or target == base:
        raise ValueError("Path escapes workspace sandbox")

    return base, target


def list_files(workspace_id: str) -> list[str]:
    base = get_workspace_dir(workspace_id, create=True)
    files: list[str] = []
    for item in base.rglob("*"):
        if not item.is_file():
            continue
        rel = item.relative_to(base)
        if "__pycache__" in rel.parts or ".venv" in rel.parts or item.suffix == ".pyc":
            continue
        files.append(rel.as_posix())
    files.sort()
    return files


def _get_python_executable(base: Path) -> str:
    venv_py = base / ".venv" / "bin" / "python"
    if venv_py.exists():
        return str(venv_py)
    return sys.executable


def read_file(workspace_id: str, rel_path: str) -> str:
    _, target = _resolve_safe_path(workspace_id, rel_path, create_root=True)
    if not target.is_file():
        raise FileNotFoundError(f"File not found: {rel_path}")
    return target.read_text(encoding="utf-8", errors="replace")


def write_file(workspace_id: str, rel_path: str, content: str) -> dict:
    base, target = _resolve_safe_path(workspace_id, rel_path, create_root=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = content if isinstance(content, str) else str(content)
    target.write_text(text, encoding="utf-8")
    return {
        "path": target.relative_to(base).as_posix(),
        "bytes": len(text.encode("utf-8")),
    }


def delete_file(workspace_id: str, rel_path: str) -> dict:
    base, target = _resolve_safe_path(workspace_id, rel_path, create_root=False)
    if not target.is_file():
        raise FileNotFoundError(f"File not found: {rel_path}")
    rel_posix = target.relative_to(base).as_posix()
    target.unlink()
    return {"deleted": rel_posix}


def rename_file(workspace_id: str, old_rel_path: str, new_rel_path: str) -> dict:
    if old_rel_path in ("upstream_context.json", ".sandbox_meta.json"):
        raise ValueError(f"Cannot rename protected file: {old_rel_path}")
    base, src = _resolve_safe_path(workspace_id, old_rel_path, create_root=False)
    if not src.is_file():
        raise FileNotFoundError(f"File not found: {old_rel_path}")
    _, dst = _resolve_safe_path(workspace_id, new_rel_path, create_root=True)
    if dst.exists():
        raise ValueError(f"Destination already exists: {new_rel_path}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    src.rename(dst)
    return {
        "old_path": src.relative_to(base).as_posix(),
        "new_path": dst.relative_to(base).as_posix(),
    }


def list_artifact_files(workspace_id: str) -> list[str]:
    base = get_workspace_dir(workspace_id, create=False)
    if not base.exists():
        return []
    artifacts: list[str] = []
    for item in base.rglob("*"):
        if not item.is_file():
            continue
        rel = item.relative_to(base)
        if "__pycache__" in rel.parts or ".venv" in rel.parts:
            continue
        if item.suffix.lower() in IMAGE_ARTIFACT_EXTS:
            artifacts.append(rel.as_posix())
    artifacts.sort()
    return artifacts


def get_disk_usage(workspace_id: str) -> dict:
    base = get_workspace_dir(workspace_id, create=False)
    if not base.exists():
        return {"disk_bytes": 0, "quota_bytes": MAX_SANDBOX_DISK_BYTES, "file_count": 0}
    total_bytes = 0
    count = 0
    for item in base.rglob("*"):
        if not item.is_file():
            continue
        rel = item.relative_to(base)
        if "__pycache__" in rel.parts or ".venv" in rel.parts:
            continue
        try:
            total_bytes += item.stat().st_size
            count += 1
        except OSError:
            pass
    return {
        "disk_bytes": total_bytes,
        "quota_bytes": MAX_SANDBOX_DISK_BYTES,
        "file_count": count,
    }


def create_zip_bytes(workspace_id: str) -> bytes:
    base = get_workspace_dir(workspace_id, create=False)
    if not base.exists():
        raise FileNotFoundError("Sandbox workspace does not exist yet")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in list_files(workspace_id):
            if rel == ".sandbox_meta.json":
                continue
            target = (base / rel).resolve()
            if target.is_file() and target.is_relative_to(base):
                zf.write(target, arcname=rel)
    return buf.getvalue()


def _build_sandbox_env(base: Path, scope_id: str) -> dict[str, str]:
    """Build a hardened subprocess env with server secrets stripped."""
    safe_home = (base / ".sandbox_tmp").resolve()
    safe_home.mkdir(parents=True, exist_ok=True)
    mpl_dir = safe_home / "mpl"
    mpl_dir.mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": os.getenv("PATH") or "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(safe_home),
        "TMPDIR": str(safe_home),
        "TEMP": str(safe_home),
        "TMP": str(safe_home),
        "MPLBACKEND": "Agg",
        "MPLCONFIGDIR": str(mpl_dir),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
        "SANDBOX_SCOPE_ID": scope_id,
    }
    if os.name == "nt":
        for key in ("SYSTEMROOT", "COMSPEC", "WINDIR"):
            val = os.getenv(key)
            if val:
                env[key] = val
    return env


def _make_preexec(timeout_s: int):
    """Apply POSIX session group and soft resource caps inside isolated subprocess."""
    if os.name == "nt":
        return None

    def _preexec() -> None:
        try:
            os.setsid()
        except Exception:
            pass
        try:
            import resource

            cpu_limit = max(5, int(timeout_s) + 5)
            resource.setrlimit(resource.RLIMIT_CPU, (cpu_limit, cpu_limit + 5))
            fsize = 64 * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))
        except Exception:
            pass

    return _preexec


def cancel_run(run_id: str) -> bool:
    info = _ACTIVE_RUNS.get(run_id)
    if not info:
        return False
    info["cancelled"] = True
    proc = info.get("proc")
    if proc is None:
        return False
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGTERM)
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass
    return True


def _run_in_docker_if_enabled(base: Path, rel_entry: str, timeout: int) -> dict | None:
    """Optional Docker container execution when SANDBOX_USE_DOCKER=1 and daemon is ready."""
    if os.getenv("SANDBOX_USE_DOCKER", "").strip() != "1" or not shutil.which("docker"):
        return None
    image = (os.getenv("SANDBOX_DOCKER_IMAGE") or "python:3.11-slim").strip()
    started = time.perf_counter()
    try:
        proc = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                "--memory",
                "512m",
                "--cpus",
                "1.0",
                "--pids-limit",
                "64",
                "-v",
                f"{base.resolve()}:/workspace",
                "-w",
                "/workspace",
                "-e",
                "MPLBACKEND=Agg",
                image,
                "python",
                rel_entry,
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return {
            "stdout": proc.stdout,
            "stderr": proc.stderr,
            "exit_code": proc.returncode,
            "duration_ms": int((time.perf_counter() - started) * 1000),
            "isolation": "docker",
            "artifacts": list_artifact_files(base.name),
        }
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        stderr = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return {
            "stdout": stdout,
            "stderr": f"{stderr}\nExecution timed out after {timeout}s".strip(),
            "exit_code": -1,
            "duration_ms": int((time.perf_counter() - started) * 1000),
            "isolation": "docker",
            "artifacts": list_artifact_files(base.name),
        }
    except Exception:
        return None


def run_script(
    workspace_id: str,
    entry_file: str = "main.py",
    timeout: int = 30,
) -> dict:
    base, target = _resolve_safe_path(workspace_id, entry_file, create_root=True)
    if not target.is_file():
        raise FileNotFoundError(f"Entry file not found: {entry_file}")

    rel_entry = target.relative_to(base).as_posix()
    docker_res = _run_in_docker_if_enabled(base, rel_entry, timeout)
    if docker_res is not None:
        return docker_res

    py_exec = _get_python_executable(base)
    env = _build_sandbox_env(base, workspace_id)
    started = time.perf_counter()
    try:
        proc = subprocess.run(
            [py_exec, rel_entry],
            cwd=str(base),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            preexec_fn=_make_preexec(timeout),
        )
        duration_ms = int((time.perf_counter() - started) * 1000)
        return {
            "stdout": proc.stdout,
            "stderr": proc.stderr,
            "exit_code": proc.returncode,
            "duration_ms": duration_ms,
            "isolation": "hardened_subprocess",
            "artifacts": list_artifact_files(workspace_id),
        }
    except subprocess.TimeoutExpired as exc:
        duration_ms = int((time.perf_counter() - started) * 1000)
        stdout = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        stderr = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return {
            "stdout": stdout,
            "stderr": f"{stderr}\nExecution timed out after {timeout}s".strip(),
            "exit_code": -1,
            "duration_ms": duration_ms,
            "isolation": "hardened_subprocess",
            "artifacts": list_artifact_files(workspace_id),
        }


async def run_script_stream(
    workspace_id: str,
    entry_file: str = "main.py",
    timeout: int = 30,
    run_id: str | None = None,
):
    """Async generator yielding live start/chunk/done events for sandbox execution."""
    base, target = _resolve_safe_path(workspace_id, entry_file, create_root=True)
    if not target.is_file():
        raise FileNotFoundError(f"Entry file not found: {entry_file}")

    rel_entry = target.relative_to(base).as_posix()
    py_exec = _get_python_executable(base)
    env = _build_sandbox_env(base, workspace_id)
    rid = run_id or uuid.uuid4().hex
    started = time.perf_counter()

    proc = await asyncio.create_subprocess_exec(
        py_exec,
        rel_entry,
        cwd=str(base),
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        preexec_fn=_make_preexec(timeout),
    )
    _ACTIVE_RUNS[rid] = {"proc": proc, "scope_id": workspace_id, "cancelled": False}
    yield {"event": "start", "run_id": rid, "entry_file": rel_entry, "isolation": "hardened_subprocess"}

    queue: asyncio.Queue = asyncio.Queue()
    stdout_parts: list[str] = []
    stderr_parts: list[str] = []

    async def _pump(stream, stream_name: str, sink: list[str]) -> None:
        while True:
            line = await stream.readline()
            if not line:
                break
            text = line.decode("utf-8", errors="replace")
            sink.append(text)
            await queue.put({"event": "chunk", "run_id": rid, "stream": stream_name, "text": text})
        await queue.put(None)

    t_out = asyncio.create_task(_pump(proc.stdout, "stdout", stdout_parts))
    t_err = asyncio.create_task(_pump(proc.stderr, "stderr", stderr_parts))

    timed_out = False
    finished_pumps = 0
    try:
        while finished_pumps < 2:
            remaining = max(0.2, timeout - (time.perf_counter() - started))
            if time.perf_counter() - started >= timeout:
                timed_out = True
                cancel_run(rid)
                break
            try:
                item = await asyncio.wait_for(queue.get(), timeout=min(0.5, remaining))
                if item is None:
                    finished_pumps += 1
                else:
                    yield item
            except asyncio.TimeoutError:
                continue

        if timed_out:
            await asyncio.wait_for(proc.wait(), timeout=3.0)
        else:
            await proc.wait()
    except Exception:
        try:
            cancel_run(rid)
        except Exception:
            pass
    finally:
        for t in (t_out, t_err):
            if not t.done():
                t.cancel()
        cancelled = bool(_ACTIVE_RUNS.get(rid, {}).get("cancelled")) and not timed_out
        _ACTIVE_RUNS.pop(rid, None)

    duration_ms = int((time.perf_counter() - started) * 1000)
    full_stdout = "".join(stdout_parts)
    full_stderr = "".join(stderr_parts)
    if timed_out:
        full_stderr = f"{full_stderr}\nExecution timed out after {timeout}s".strip()
        exit_code = -1
    elif cancelled:
        full_stderr = f"{full_stderr}\nExecution cancelled by user.".strip()
        exit_code = -2
    else:
        exit_code = proc.returncode if proc.returncode is not None else 0

    yield {
        "event": "done",
        "run_id": rid,
        "entry_file": rel_entry,
        "exit_code": exit_code,
        "duration_ms": duration_ms,
        "stdout": full_stdout,
        "stderr": full_stderr,
        "cancelled": cancelled,
        "timed_out": timed_out,
        "artifacts": list_artifact_files(workspace_id),
    }


def _package_to_import_candidates(pkg_name: str) -> list[str]:
    lowered = pkg_name.lower()
    candidates = []
    if lowered in _IMPORT_ALIASES:
        candidates.append(_IMPORT_ALIASES[lowered])
    normalized = lowered.replace("-", "_")
    if normalized not in candidates:
        candidates.append(normalized)
    if lowered not in candidates:
        candidates.append(lowered)
    return candidates


def check_dependencies(workspace_id: str) -> dict:
    base, req_path = _resolve_safe_path(workspace_id, "requirements.txt", create_root=True)
    if not req_path.is_file():
        return {"has_requirements": False, "installed": [], "missing": [], "venv": (base / ".venv" / "bin" / "python").exists()}

    installed: list[str] = []
    missing: list[str] = []
    venv_py = base / ".venv" / "bin" / "python"

    pkgs: list[str] = []
    for raw_line in req_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        pkg = re.split(r"[\[=<>!~;@\s]", line, maxsplit=1)[0].strip()
        if pkg:
            pkgs.append(pkg)

    if venv_py.exists() and pkgs:
        check_script = (
            "import importlib.util, json, sys\n"
            "mods = json.loads(sys.argv[1])\n"
            "out = {k: any(importlib.util.find_spec(m) is not None for m in cands) for k, cands in mods.items()}\n"
            "print(json.dumps(out))\n"
        )
        mapping = {p: _package_to_import_candidates(p) for p in pkgs}
        try:
            res = subprocess.run(
                [str(venv_py), "-c", check_script, __import__("json").dumps(mapping)],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                status_map = __import__("json").loads(res.stdout.strip().splitlines()[-1])
                for p in pkgs:
                    (installed if status_map.get(p) else missing).append(p)
                return {
                    "has_requirements": True,
                    "installed": installed,
                    "missing": missing,
                    "venv": True,
                }
        except Exception:
            pass

    for pkg in pkgs:
        found = any(
            importlib.util.find_spec(mod) is not None
            for mod in _package_to_import_candidates(pkg)
        )
        if found:
            installed.append(pkg)
        else:
            missing.append(pkg)

    return {
        "has_requirements": True,
        "installed": installed,
        "missing": missing,
        "venv": venv_py.exists(),
    }


def install_requirements(workspace_id: str, timeout: int = 90) -> dict:
    """Create a sandbox .venv (sharing system site-packages) and install requirements.txt."""
    base, req_path = _resolve_safe_path(workspace_id, "requirements.txt", create_root=True)
    if not req_path.is_file():
        raise FileNotFoundError("requirements.txt not found in sandbox")

    venv_dir = base / ".venv"
    venv_py = venv_dir / "bin" / "python"
    if not venv_py.exists():
        vproc = subprocess.run(
            [sys.executable, "-m", "venv", "--system-site-packages", str(venv_dir)],
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        if vproc.returncode != 0 or not venv_py.exists():
            return {
                "success": False,
                "stdout": vproc.stdout,
                "stderr": vproc.stderr or "Could not create sandbox virtual environment.",
                "dependencies": check_dependencies(workspace_id),
            }

    pip_proc = subprocess.run(
        [str(venv_py), "-m", "pip", "install", "-q", "-r", str(req_path)],
        cwd=str(base),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    return {
        "success": pip_proc.returncode == 0,
        "stdout": pip_proc.stdout,
        "stderr": pip_proc.stderr,
        "dependencies": check_dependencies(workspace_id),
    }
