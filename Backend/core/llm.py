import json
import os
import re

import httpx

OLLAMA_CHAT_URL = os.getenv("OLLAMA_CHAT_URL", "http://localhost:11434/api/chat")
DEFAULT_OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3")

DEFAULT_MODELS = {
    "ollama": DEFAULT_OLLAMA_MODEL,
    "openai": "gpt-4o-mini",
    "gemini": os.getenv("DEFAULT_LLM_MODEL", "gemini-2.5-flash"),
    "openrouter": "openai/gpt-4o-mini",
    "anthropic": "claude-3-5-haiku-latest",
}

OPENAI_COMPAT_URLS = {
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
) -> str:
    cfg = config or {}
    default_provider = (os.getenv("DEFAULT_LLM_PROVIDER") or "ollama").strip().lower()
    provider = (cfg.get("provider") or default_provider).strip().lower()
    api_key = (cfg.get("api_key") or "").strip()
    if not api_key and provider == "gemini":
        api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    model = (cfg.get("model") or "").strip() or DEFAULT_MODELS.get(provider, "")

    if provider not in DEFAULT_MODELS:
        raise ValueError(f"Unsupported LLM provider: '{provider}'")

    if provider != "ollama" and not api_key:
        raise ValueError(f"An API key is required for provider '{provider}'.")

    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": prompt})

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
                if json_mode:
                    payload["format"] = "json"
                res = await client.post(ollama_url, json=payload)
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
                if json_mode and provider == "openai":
                    payload["response_format"] = {"type": "json_object"}
                try:
                    res = await client.post(
                        OPENAI_COMPAT_URLS[provider],
                        headers=headers,
                        json=payload,
                        timeout=min(timeout, 12.0) if (provider == "gemini" and model != "gemini-2.5-flash") else timeout,
                    )
                except httpx.TimeoutException:
                    if provider == "gemini" and model != "gemini-2.5-flash":
                        payload["model"] = "gemini-2.5-flash"
                        res = await client.post(
                            OPENAI_COMPAT_URLS[provider],
                            headers=headers,
                            json=payload,
                        )
                    else:
                        raise
                if provider == "gemini" and res.status_code in (404, 429, 503) and model != "gemini-2.5-flash":
                    payload["model"] = "gemini-2.5-flash"
                    res = await client.post(
                        OPENAI_COMPAT_URLS[provider],
                        headers=headers,
                        json=payload,
                    )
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
                "max_tokens": 1024,
                "messages": [{"role": "user", "content": prompt}],
            }
            if system_prompt:
                payload["system"] = system_prompt
            res = await client.post(
                "https://api.anthropic.com/v1/messages",
                headers=headers,
                json=payload,
            )
            _raise_for_provider_status(provider, res)
            data = res.json()
            blocks = data.get("content", [])
            return "".join(
                block.get("text", "")
                for block in blocks
                if isinstance(block, dict) and block.get("type") == "text"
            )
    except httpx.RequestError as exc:
        raise ValueError(f"Could not connect to {provider}: {exc}") from exc


def _parse_json_reply(raw: str) -> dict:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return json.loads(cleaned)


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
