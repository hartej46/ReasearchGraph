import importlib.util
import re
import subprocess
import sys
import time
from pathlib import Path

SANDBOXES_ROOT = Path(__file__).resolve().parent.parent / "sandboxes"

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


def run_script(
    workspace_id: str,
    entry_file: str = "main.py",
    timeout: int = 30,
) -> dict:
    base, target = _resolve_safe_path(workspace_id, entry_file, create_root=True)
    if not target.is_file():
        raise FileNotFoundError(f"Entry file not found: {entry_file}")

    rel_entry = target.relative_to(base).as_posix()
    py_exec = _get_python_executable(base)
    started = time.perf_counter()
    try:
        proc = subprocess.run(
            [py_exec, rel_entry],
            cwd=str(base),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        duration_ms = int((time.perf_counter() - started) * 1000)
        return {
            "stdout": proc.stdout,
            "stderr": proc.stderr,
            "exit_code": proc.returncode,
            "duration_ms": duration_ms,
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
