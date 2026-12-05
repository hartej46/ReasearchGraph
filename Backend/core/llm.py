import asyncio
import json
import os
import re
from pathlib import Path

import httpx
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=True)

OLLAMA_CHAT_URL = os.getenv("OLLAMA_CHAT_URL", "http://localhost:11434/api/chat")
DEFAULT_OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3")

DEFAULT_MODELS = {
    "groq": "openai/gpt-oss-120b",
    "ollama": DEFAULT_OLLAMA_MODEL,
    "openai": "gpt-4o-mini",
    "gemini": os.getenv("DEFAULT_LLM_MODEL", "gemini-3.8-flash"),
    "openrouter": "openai/gpt-4o-mini",
    "anthropic": "claude-3-5-haiku-latest",
}

OPENAI_COMPAT_URLS = {
    "groq": "https://api.groq.com/openai/v1/chat/completions",
    "openai": "https://api.openai.com/v1/chat/completions",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
    "openrouter": "https://openrouter.ai/api/v1/chat/completions",
}


def _extract_error_detail(res: httpx.Response) -> str:
    try:
        payload = res.json()
        if isinstance(payload, dict):
            err = payload.get("error")
            if isinstance(err, dict) and err.get("message"):
                return str(err["message"])
            if isinstance(err, str) and err:
                return err
            if payload.get("detail"):
                return str(payload["detail"])
            if payload.get("message"):
                return str(payload["message"])
    except Exception:
        pass
    return res.text.strip()[:200] or f"HTTP {res.status_code}"


def _raise_for_provider_status(provider: str, res: httpx.Response) -> None:
    if res.status_code in (401, 403):
        detail = _extract_error_detail(res)
        raise ValueError(
            f"Authentication failed ({res.status_code}) for {provider}: {detail}"
        )
    if res.status_code == 429:
        detail = _extract_error_detail(res)
        raise ValueError(f"Rate limit exceeded (429) for {provider}: {detail}")
    if res.status_code >= 400:
        detail = _extract_error_detail(res)
        raise ValueError(f"{provider} request failed ({res.status_code}): {detail}")


async def call_llm(
    prompt: str,
    system_prompt: str = "",
    config: dict | None = None,
    *,
    timeout: float = 120.0,
    json_mode: bool = False,
    max_tokens: int | None = None,
) -> str:
    cfg = config or {}
    has_groq_key = bool((os.getenv("GROQ_API_KEY") or "").strip())
    default_provider = (
        os.getenv("DEFAULT_LLM_PROVIDER") or ("groq" if has_groq_key else "ollama")
    ).strip().lower()
    provider = (cfg.get("provider") or default_provider).strip().lower()
    api_key = (cfg.get("api_key") or "").strip()
    if not api_key and provider == "gemini":
        api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    elif not api_key and provider == "groq":
        api_key = (os.getenv("GROQ_API_KEY") or "").strip()
    model = (cfg.get("model") or "").strip() or DEFAULT_MODELS.get(provider, "")

    if provider not in DEFAULT_MODELS:
        raise ValueError(f"Unsupported LLM provider: '{provider}'")

    if provider != "ollama" and not api_key:
        raise ValueError(f"An API key is required for provider '{provider}'.")

    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": prompt})

    transient_statuses = {429, 500, 502, 503, 504}
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                if provider == "ollama":
                    raw_base = (cfg.get("base_url") or "").strip().rstrip("/")
                    if raw_base:
                        if not raw_base.lower().startswith(("http://", "https://")):
                            raise ValueError(
                                "Invalid Ollama base URL: must start with 'http://' or 'https://'."
                            )
                        ollama_url = f"{raw_base}/api/chat"
                    else:
                        ollama_url = OLLAMA_CHAT_URL
                    payload = {
                        "model": model,
                        "messages": messages,
                        "stream": False,
                    }
                    if max_tokens is not None:
                        payload["options"] = {"num_predict": int(max_tokens)}
                    if json_mode:
                        payload["format"] = "json"
                    res = await client.post(ollama_url, json=payload)
                    if res.status_code in transient_statuses and attempt < 2:
                        await asyncio.sleep(1.2 * (attempt + 1))
                        continue
                    _raise_for_provider_status(provider, res)
                    data = res.json()
                    return str(data["message"]["content"])

                if provider in OPENAI_COMPAT_URLS:
                    headers = {
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    }
                    payload = {
                        "model": model,
                        "messages": messages,
                    }
                    eff_max_tokens = max_tokens if max_tokens is not None else (6000 if json_mode else None)
                    if eff_max_tokens is not None:
                        payload["max_tokens"] = int(eff_max_tokens)
                    if json_mode and provider == "openai":
                        payload["response_format"] = {"type": "json_object"}
                    res = await client.post(
                        OPENAI_COMPAT_URLS[provider],
                        headers=headers,
                        json=payload,
                    )
                    if res.status_code in transient_statuses and attempt < 2:
                        await asyncio.sleep(1.2 * (attempt + 1))
                        continue
                    _raise_for_provider_status(provider, res)
                    data = res.json()
                    return str(data["choices"][0]["message"]["content"])

                # Anthropic Messages API
                headers = {
                    "x-api-key": api_key,
                    "anthropic-version": "2023-06-01",
                    "Content-Type": "application/json",
                }
                payload = {
                    "model": model,
                    "max_tokens": int(max_tokens) if max_tokens is not None else (6000 if json_mode else 1024),
                    "messages": [{"role": "user", "content": prompt}],
                }
                if system_prompt:
                    payload["system"] = system_prompt
                res = await client.post(
                    "https://api.anthropic.com/v1/messages",
                    headers=headers,
                    json=payload,
                )
                if res.status_code in transient_statuses and attempt < 2:
                    await asyncio.sleep(1.2 * (attempt + 1))
                    continue
                _raise_for_provider_status(provider, res)
                data = res.json()
                blocks = data.get("content", [])
                return "".join(
                    block.get("text", "")
                    for block in blocks
                    if isinstance(block, dict) and block.get("type") == "text"
                )
        except httpx.RequestError as exc:
            last_exc = exc
            if attempt < 2 and provider != "ollama":
                await asyncio.sleep(1.2 * (attempt + 1))
                continue
            raise ValueError(f"Could not connect to {provider}: {exc}") from exc

    raise ValueError(f"{provider} request failed after retries: {last_exc}")


def _parse_json_reply(raw: str) -> dict:
    cleaned = (raw or "").strip()
    if not cleaned:
        raise ValueError("LLM returned an empty JSON response.")
    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", cleaned, flags=re.IGNORECASE).strip()
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", cleaned, flags=re.IGNORECASE)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    candidate = cleaned[start : end + 1] if (start != -1 and end > start) else cleaned
    for attempt in (candidate, re.sub(r",(\s*[}\]])", r"\1", candidate)):
        try:
            parsed = json.loads(attempt, strict=False)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue
    return json.loads(candidate, strict=False)


async def call_llm_json(
    prompt: str,
    system_prompt: str = "",
    config: dict | None = None,
    timeout: float = 120.0,
) -> dict:
    raw = await call_llm(
        prompt,
        system_prompt=system_prompt,
        config=config,
        timeout=timeout,
        json_mode=True,
    )
    return _parse_json_reply(raw)


def resolve_verifier_config(
    primary_config: dict | None = None,
    verifier_config: dict | None = None,
) -> dict | None:
    """Resolve optional verification/embedding model override, falling back to primary config."""
    if not verifier_config:
        return primary_config

    v_provider = (verifier_config.get("provider") or "").strip().lower()
    v_model = (verifier_config.get("model") or "").strip()
    v_key = (verifier_config.get("api_key") or "").strip()
    if not (v_provider or v_model or v_key):
        return primary_config

    primary = primary_config or {}
    p_provider = (primary.get("provider") or "ollama").strip().lower()
    provider = v_provider or p_provider
    api_key = v_key or ((primary.get("api_key") or "").strip() if provider == p_provider else "")
    base_url = (verifier_config.get("base_url") or "").strip().rstrip("/") or (
        (primary.get("base_url") or "").strip().rstrip("/") if provider == p_provider else ""
    )
    return {
        "provider": provider,
        "model": v_model,
        "api_key": api_key,
        "base_url": base_url,
    }


async def call_verifier(
    prompt: str,
    system_prompt: str = "",
    config: dict | None = None,
    verifier_config: dict | None = None,
    *,
    timeout: float = 60.0,
    json_mode: bool = False,
) -> str:
    """Invoke optional verification model override, falling back to primary LLM config."""
    effective = resolve_verifier_config(config, verifier_config)
    return await call_llm(
        prompt,
        system_prompt=system_prompt,
        config=effective,
        timeout=timeout,
        json_mode=json_mode,
    )


async def call_verifier_json(
    prompt: str,
    system_prompt: str = "",
    config: dict | None = None,
    verifier_config: dict | None = None,
    timeout: float = 60.0,
) -> dict:
    """Invoke optional verification model override and parse its JSON response."""
    raw = await call_verifier(
        prompt,
        system_prompt=system_prompt,
        config=config,
        verifier_config=verifier_config,
        timeout=timeout,
        json_mode=True,
    )
    return _parse_json_reply(raw)


def _format_files_for_verifier(files_or_code: dict | list | str) -> str:
    if isinstance(files_or_code, str):
        return f"=== script.py ===\n{files_or_code[:6000]}"
    if isinstance(files_or_code, dict):
        parts = []
        for path, content in list(files_or_code.items())[:8]:
            parts.append(f"=== {path} ===\n{str(content)[:3500]}")
        return "\n\n".join(parts)[:10000]
    if isinstance(files_or_code, list):
        parts = []
        for item in files_or_code[:8]:
            if isinstance(item, dict) and item.get("path"):
                parts.append(f"=== {item['path']} ===\n{str(item.get('content') or '')[:3500]}")
        return "\n\n".join(parts)[:10000]
    return str(files_or_code or "")[:6000]


async def verify_code_execution(
    goal: str,
    files_or_code: dict | list | str,
    run_result: dict | None,
    verifier_config: dict | None = None,
    primary_config: dict | None = None,
    *,
    timeout: float = 45.0,
) -> dict:
    """Verify code execution, correctness, and anti-stub compliance using call_verifier()."""
    res = run_result or {}
    raw_exit = res.get("exit_code")
    exit_code = int(raw_exit) if isinstance(raw_exit, (int, float)) else -1
    stdout = str(res.get("stdout") or "").strip()
    stderr = str(res.get("stderr") or "").strip()
    entry_file = str(res.get("entry_file") or "main.py").strip()

    code_block = _format_files_for_verifier(files_or_code)
    verifier_system = (
        "You are a strict ML code verification reviewer. Inspect the goal, source code, "
        "exit code, stdout, and stderr, then return ONLY strict JSON."
    )
    verifier_prompt = f"""Evaluate whether this experiment/code execution genuinely succeeded and faithfully implements the requested goal.

Goal / Paper / Experiment Objective:
{(goal or "Run the research experiment cleanly on CPU and compute real metrics.").strip()[:1200]}

Entry File Executed: {entry_file}
Exit Code: {exit_code}

STDOUT (last 2000 chars):
{stdout[-2000:] or "(empty)"}

STDERR (last 2000 chars):
{stderr[-2000:] or "(empty)"}

Source Code / Files:
{code_block or "(none)"}

STRICT REJECTION RULES — set "passed": false if ANY apply:
1. Non-zero exit code ({exit_code} != 0) or unhandled traceback/exception in stderr/stdout.
2. Placeholder or stubbed implementation (`pass`, `TODO`, `NotImplementedError`, hardcoded fake metrics, or dummy print statements that do not actually compute results from data/algorithms).
3. Code or output fails to address the requested paper mechanism or experiment goal.

Return ONLY strict JSON matching this exact schema:
{{
  "passed": true,
  "summary": "1-sentence verdict",
  "issues": ["specific bug, traceback, stub, or missing requirement"],
  "fix_instructions": "concrete file-level instructions for the coder agent to fix (empty string if passed)"
}}"""

    try:
        parsed = await call_verifier_json(
            verifier_prompt,
            system_prompt=verifier_system,
            config=primary_config,
            verifier_config=verifier_config,
            timeout=timeout,
        )
        if not isinstance(parsed, dict):
            raise ValueError("Verifier did not return a JSON object")

        llm_passed = bool(parsed.get("passed"))
        passed = llm_passed and (exit_code == 0)

        raw_issues = parsed.get("issues")
        issues = (
            [str(item).strip() for item in raw_issues if str(item).strip()][:6]
            if isinstance(raw_issues, list)
            else []
        )
        if exit_code != 0 and not issues:
            err_tail = (stderr or stdout or f"Process exited with code {exit_code}").splitlines()[-1][:240]
            issues.append(f"Non-zero exit code {exit_code}: {err_tail}")

        summary = str(parsed.get("summary") or "").strip()
        if not summary:
            summary = (
                "Execution verified and matches goal."
                if passed
                else (issues[0] if issues else f"Verification failed (exit code {exit_code}).")
            )

        fix_instructions = "" if passed else str(parsed.get("fix_instructions") or "").strip()
        if not passed and not fix_instructions:
            fix_instructions = (
                "Resolve the listed issues in the target file(s): " + "; ".join(issues)
                if issues
                else f"Fix the runtime error in {entry_file} so exit_code == 0 and real computed output is printed."
            )

        return {
            "passed": passed,
            "summary": summary,
            "issues": [] if passed else issues,
            "fix_instructions": fix_instructions,
        }
    except Exception:
        passed = exit_code == 0
        err_tail = (stderr or stdout).strip()[-800:]
        issues = [] if passed else [err_tail or f"Execution failed with exit code {exit_code}."]
        return {
            "passed": passed,
            "summary": (
                "Execution succeeded with exit code 0 (verifier fallback)."
                if passed
                else f"Execution failed with exit code {exit_code} (verifier fallback)."
            ),
            "issues": issues,
            "fix_instructions": (
                ""
                if passed
                else f"Fix the error in {entry_file} shown below and re-run:\n{err_tail or f'Exit code {exit_code}'}"
            ),
        }
