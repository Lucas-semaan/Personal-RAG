"""Provider-agnostic LLM streaming abstraction for local-doc-rag.

Supports seamlessly switching between:
- agy          : Antigravity CLI (OAuth subscription, no API key)
- claude_cli   : Claude Code CLI (Anthropic subscription, no API key)
- anthropic    : Anthropic Messages API (Claude via API key)
- openai_compat: OpenAI / Mistral / Groq / OpenRouter / LM Studio (OpenAI-compatible API)
- ollama       : Local Ollama server (100% offline/private)
- gemini_cli   : Official npm Gemini CLI
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, AsyncIterator

import httpx

from .config import PROJECT_ROOT

logger = logging.getLogger("local_doc_rag.providers")

LLM_CONFIG_PATH = PROJECT_ROOT / "data" / "llm_config.json"
CLI_WORK_DIR = PROJECT_ROOT / "data" / "llm_cli_cwd"

DEFAULT_PROVIDER_MODELS: dict[str, list[dict[str, str]]] = {
    "agy": [
        {"id": "auto", "label": "Auto (Recommandé)"},
        {"id": "gemini-4-carbon-medium", "label": "Rapide (Carbon)"},
        {"id": "gemini-4-neon-medium", "label": "Équilibré (Neon)"},
        {"id": "gemini-4-neon-high", "label": "Approfondi (Neon High)"},
    ],
    "claude_cli": [
        {"id": "default", "label": "Auto (Claude défaut)"},
        {"id": "sonnet", "label": "Claude Sonnet"},
        {"id": "opus", "label": "Claude Opus"},
        {"id": "haiku", "label": "Claude Haiku (Rapide)"},
    ],
    "anthropic": [
        {"id": "claude-sonnet-4-5", "label": "Claude Sonnet 4.5"},
        {"id": "claude-opus-4-1", "label": "Claude Opus 4.1"},
        {"id": "claude-3-7-sonnet-latest", "label": "Claude 3.7 Sonnet"},
        {"id": "claude-3-5-haiku-latest", "label": "Claude 3.5 Haiku"},
    ],
    "openai_compat": [
        {"id": "gpt-4.1-mini", "label": "GPT-4.1 mini"},
        {"id": "gpt-4.1", "label": "GPT-4.1"},
        {"id": "gpt-4o", "label": "GPT-4o"},
        {"id": "mistral-large-latest", "label": "Mistral Large"},
    ],
    "ollama": [],
    "gemini_cli": [
        {"id": "auto", "label": "Auto (Gemini CLI)"},
        {"id": "gemini-2.5-pro", "label": "Gemini 2.5 Pro"},
        {"id": "gemini-2.5-flash", "label": "Gemini 2.5 Flash"},
    ],
}

PROVIDER_METADATA: dict[str, dict[str, Any]] = {
    "agy": {
        "label": "Antigravity CLI",
        "short_label": "Antigravity",
        "kind": "cli",
        "needs_api_key": False,
        "needs_base_url": False,
        "hint": "Abonnement OAuth via agy CLI (aucune clé API).",
    },
    "claude_cli": {
        "label": "Claude Code CLI",
        "short_label": "Claude CLI",
        "kind": "cli",
        "needs_api_key": False,
        "needs_base_url": False,
        "hint": "Abonnement Claude Pro/Max via `claude` CLI (aucune clé API).",
    },
    "anthropic": {
        "label": "Anthropic API (Claude)",
        "short_label": "Claude API",
        "kind": "api",
        "needs_api_key": True,
        "needs_base_url": False,
        "env_key": "ANTHROPIC_API_KEY",
        "hint": "API officielle Anthropic Messages (streaming natif).",
    },
    "openai_compat": {
        "label": "OpenAI / Compatible",
        "short_label": "OpenAI / Compat",
        "kind": "api",
        "needs_api_key": True,
        "needs_base_url": True,
        "default_base_url": "https://api.openai.com/v1",
        "env_key": "OPENAI_API_KEY",
        "hint": "Compatible OpenAI, Mistral, Groq, OpenRouter, LM Studio.",
    },
    "ollama": {
        "label": "Ollama (100 % Local)",
        "short_label": "Ollama",
        "kind": "local",
        "needs_api_key": False,
        "needs_base_url": True,
        "default_base_url": "http://127.0.0.1:11434",
        "hint": "Modèles locaux sur votre machine, 100 % hors ligne.",
    },
    "gemini_cli": {
        "label": "Gemini CLI (npm)",
        "short_label": "Gemini CLI",
        "kind": "cli",
        "needs_api_key": False,
        "needs_base_url": False,
        "hint": "CLI officiel `@google/gemini-cli` via OAuth.",
    },
}


def _mask_secret(secret: str) -> str:
    s = (secret or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "••••"
    return f"{s[:6]}…{s[-4:]}"


def find_agy_cmd() -> list[str] | None:
    env_override = os.getenv("AGY_CLI_PATH", "").strip()
    if env_override and Path(env_override).exists():
        return [env_override]
    local_appdata = os.getenv("LOCALAPPDATA")
    candidates: list[Path] = []
    if local_appdata:
        candidates.append(Path(local_appdata) / "agy" / "bin" / "agy.exe")
    candidates.append(Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe")
    for candidate in candidates:
        if candidate.exists():
            return [str(candidate)]
    found = shutil.which("agy.exe") or shutil.which("agy")
    return [found] if found else None


def find_claude_cmd() -> list[str] | None:
    env_override = os.getenv("CLAUDE_CLI_PATH", "").strip()
    if env_override and Path(env_override).exists():
        return [env_override]
    for name in ("claude.exe", "claude.cmd", "claude"):
        found = shutil.which(name)
        if found:
            return [found]
    appdata = os.getenv("APPDATA")
    local_appdata = os.getenv("LOCALAPPDATA")
    candidates = [
        Path.home() / ".local" / "bin" / "claude.exe",
        Path.home() / ".claude" / "local" / "claude.exe",
    ]
    if appdata:
        candidates.append(Path(appdata) / "npm" / "claude.cmd")
    if local_appdata:
        candidates.append(Path(local_appdata) / "Programs" / "claude" / "claude.exe")
    for c in candidates:
        if c.exists():
            return [str(c)]
    return None


def find_gemini_cli_cmd() -> list[str] | None:
    env_override = os.getenv("GEMINI_CLI_PATH", "").strip()
    if env_override and Path(env_override).exists():
        return [env_override]
    for name in ("gemini.cmd", "gemini.exe", "gemini"):
        found = shutil.which(name)
        if found and not found.lower().endswith(".ps1"):
            return [found]
    appdata = os.getenv("APPDATA")
    if appdata:
        cand = Path(appdata) / "npm" / "gemini.cmd"
        if cand.exists():
            return [str(cand)]
    return None


def load_llm_config() -> dict[str, Any]:
    default_provider = os.getenv("LLM_PROVIDER", "").strip().lower() or "agy"
    if default_provider not in PROVIDER_METADATA:
        default_provider = "agy"
    default_model = os.getenv("LLM_MODEL", "").strip() or "auto"

    cfg: dict[str, Any] = {
        "active_provider": default_provider,
        "active_model": default_model,
        "providers": {
            "agy": {"model": "auto"},
            "claude_cli": {"model": "sonnet"},
            "anthropic": {"model": "claude-sonnet-4-5", "api_key": ""},
            "openai_compat": {
                "base_url": os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").strip(),
                "model": "gpt-4.1-mini",
                "api_key": "",
            },
            "ollama": {
                "base_url": os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").strip(),
                "model": "",
            },
            "gemini_cli": {"model": "auto"},
        },
    }

    if LLM_CONFIG_PATH.exists():
        try:
            saved = json.loads(LLM_CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                if saved.get("active_provider") in PROVIDER_METADATA:
                    cfg["active_provider"] = saved["active_provider"]
                if isinstance(saved.get("active_model"), str) and saved["active_model"].strip():
                    cfg["active_model"] = saved["active_model"].strip()
                saved_provs = saved.get("providers") or {}
                if isinstance(saved_provs, dict):
                    for pid, pvals in saved_provs.items():
                        if pid in cfg["providers"] and isinstance(pvals, dict):
                            cfg["providers"][pid].update(pvals)
        except Exception as exc:
            logger.warning("Impossible de lire %s : %s", LLM_CONFIG_PATH, exc)

    return cfg


def save_llm_config(patch: dict[str, Any]) -> dict[str, Any]:
    cfg = load_llm_config()
    if patch.get("active_provider") in PROVIDER_METADATA:
        cfg["active_provider"] = patch["active_provider"]
    if isinstance(patch.get("active_model"), str):
        cfg["active_model"] = patch["active_model"].strip() or "auto"

    incoming_provs = patch.get("providers")
    if isinstance(incoming_provs, dict):
        for pid, pvals in incoming_provs.items():
            if pid not in cfg["providers"] or not isinstance(pvals, dict):
                continue
            target = cfg["providers"][pid]
            for k, v in pvals.items():
                if k == "api_key":
                    # Only update key when user explicitly provides a new value or clears it
                    if v is None:
                        continue
                    s_val = str(v).strip()
                    if s_val == "__CLEAR__":
                        target["api_key"] = ""
                    elif s_val and not s_val.startswith("••••") and "…" not in s_val:
                        target["api_key"] = s_val
                elif k in {"base_url", "model"}:
                    target[k] = str(v or "").strip()

    LLM_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LLM_CONFIG_PATH.write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return cfg


def _get_effective_api_key(provider_id: str, cfg: dict[str, Any]) -> str:
    p_cfg = (cfg.get("providers") or {}).get(provider_id) or {}
    saved_key = str(p_cfg.get("api_key") or "").strip()
    if saved_key:
        return saved_key
    env_name = PROVIDER_METADATA.get(provider_id, {}).get("env_key")
    if env_name:
        return os.getenv(env_name, "").strip()
    return ""


async def _probe_ollama_models(base_url: str) -> tuple[bool, list[dict[str, str]]]:
    url = (base_url or "http://127.0.0.1:11434").rstrip("/") + "/api/tags"
    try:
        async with httpx.AsyncClient(timeout=0.8, trust_env=False) as client:
            resp = await client.get(url)
            if resp.status_code != 200:
                return False, []
            data = resp.json()
            models_out: list[dict[str, str]] = []
            for m in data.get("models") or []:
                name = str(m.get("name") or "").strip()
                if name:
                    models_out.append({"id": name, "label": name})
            return True, models_out
    except Exception:
        return False, []


async def get_providers_status() -> dict[str, Any]:
    """Return all supported providers, availability, models, and sanitized config."""
    cfg = load_llm_config()
    ollama_url = (cfg["providers"]["ollama"].get("base_url") or "http://127.0.0.1:11434").strip()
    ollama_ok, ollama_models = await _probe_ollama_models(ollama_url)
    ollama_bin = shutil.which("ollama") is not None

    providers_list: list[dict[str, Any]] = []
    for pid, meta in PROVIDER_METADATA.items():
        p_cfg = cfg["providers"].get(pid, {})
        models = list(DEFAULT_PROVIDER_MODELS.get(pid, []))
        available = False
        status_text = "Non configuré"

        if pid == "agy":
            available = find_agy_cmd() is not None
            status_text = "Connecté (CLI détecté)" if available else "agy.exe introuvable"
        elif pid == "claude_cli":
            available = find_claude_cmd() is not None
            status_text = "Prêt (claude CLI détecté)" if available else "Installer Claude Code CLI"
        elif pid == "gemini_cli":
            available = find_gemini_cli_cmd() is not None
            status_text = "Prêt (gemini CLI détecté)" if available else "gemini CLI introuvable"
        elif pid == "anthropic":
            key = _get_effective_api_key("anthropic", cfg)
            available = bool(key)
            status_text = "Clé API configurée" if available else "Clé ANTHROPIC_API_KEY requise"
        elif pid == "openai_compat":
            key = _get_effective_api_key("openai_compat", cfg)
            base_url = str(p_cfg.get("base_url") or meta["default_base_url"]).strip()
            is_local_endpoint = "127.0.0.1" in base_url or "localhost" in base_url
            available = bool(key) or is_local_endpoint
            status_text = (
                "Endpoint local prêt"
                if (is_local_endpoint and not key)
                else ("Clé API configurée" if key else "Clé API requise")
            )
        elif pid == "ollama":
            models = ollama_models
            available = ollama_ok and len(ollama_models) > 0
            if ollama_ok and ollama_models:
                status_text = f"Actif ({len(ollama_models)} modèle(s))"
            elif ollama_ok:
                status_text = "Actif (aucun modèle téléchargé)"
            elif ollama_bin:
                status_text = "Installé (service arrêté)"
            else:
                status_text = "Ollama non installé"

        saved_model = str(p_cfg.get("model") or "").strip()
        if saved_model and not any(m["id"] == saved_model for m in models):
            models.insert(0, {"id": saved_model, "label": f"{saved_model} (personnalisé)"})

        api_key = _get_effective_api_key(pid, cfg)
        providers_list.append(
            {
                "id": pid,
                "label": meta["label"],
                "short_label": meta["short_label"],
                "kind": meta["kind"],
                "hint": meta["hint"],
                "available": available,
                "status_text": status_text,
                "needs_api_key": meta["needs_api_key"],
                "needs_base_url": meta["needs_base_url"],
                "has_api_key": bool(api_key),
                "api_key_masked": _mask_secret(api_key),
                "base_url": str(p_cfg.get("base_url") or meta.get("default_base_url", "")),
                "selected_model": saved_model or (models[0]["id"] if models else ""),
                "models": models,
            }
        )

    return {
        "active_provider": cfg["active_provider"],
        "active_model": cfg["active_model"],
        "providers": providers_list,
    }


# ---------------------------------------------------------------------------
# Streaming implementations per provider
# ---------------------------------------------------------------------------


async def _stream_agy(
    context_text: str,
    model: str | None,
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    cmd_base = find_agy_cmd()
    if not cmd_base:
        yield (
            "error",
            {
                "message": (
                    "Antigravity CLI (agy.exe) introuvable sur ce PC. "
                    "Choisissez un autre fournisseur dans les paramètres (Claude, Ollama, OpenAI…) "
                    "ou installez agy CLI."
                )
            },
        )
        return

    CLI_WORK_DIR.mkdir(parents=True, exist_ok=True)
    # Windows CreateProcessW 32,767-char limit safeguard
    safe_prompt = context_text
    if len(safe_prompt) > 24000:
        safe_prompt = safe_prompt[:23950] + "\n...(extraits tronques)"

    cmd = [*cmd_base, "--output-format", "stream-json", "--disable-slash-commands"]
    if model and model not in {"auto", "default"}:
        cmd.extend(["--model", model])
    cmd.extend(["-p", safe_prompt])

    env = os.environ.copy()
    env.setdefault("NO_COLOR", "1")
    env.pop("GEMINI_API_KEY", None)

    creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(CLI_WORK_DIR),
            env=env,
            creationflags=creationflags,
        )
    except Exception as exc:
        yield ("error", {"message": f"Impossible de lancer agy CLI : {exc}"})
        return

    assert proc.stdout is not None and proc.stderr is not None
    stderr_lines: list[str] = []

    async def _drain_stderr() -> None:
        while True:
            raw = await proc.stderr.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").strip()
            if line:
                stderr_lines.append(line)

    stderr_task = asyncio.create_task(_drain_stderr())
    emitted_any = False
    used_model = model if (model and model not in {"auto", "default"}) else "Auto (Antigravity)"
    result_stats: dict[str, Any] = {}

    try:
        while True:
            raw_line = await proc.stdout.readline()
            if not raw_line:
                break
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line or not line.startswith("{"):
                continue
            try:
                evt = json.loads(line)
            except json.JSONDecodeError:
                continue

            evt_name = evt.get("event") or evt.get("type")
            if evt_name == "init":
                init_obj = evt.get("init") or {}
                if init_obj.get("model"):
                    used_model = str(init_obj["model"])
                yield ("meta", {"provider": "agy", "provider_label": "Antigravity", "model": used_model})
            elif evt_name == "step_update":
                su = evt.get("step_update") or {}
                if su.get("step_type") == "agent_response":
                    delta = su.get("text_delta")
                    if isinstance(delta, str) and delta:
                        emitted_any = True
                        yield ("delta", {"text": delta})
            elif evt_name == "result":
                res = evt.get("result") or evt
                if isinstance(res.get("usage"), dict):
                    result_stats = res["usage"]
                status = str(res.get("status", "")).upper()
                if status and status not in {"SUCCESS", "OK"}:
                    err_msg = res.get("error") or res.get("message") or f"Statut {status}"
                    yield ("error", {"message": str(err_msg)})
                elif not emitted_any and isinstance(res.get("response"), str) and res["response"]:
                    emitted_any = True
                    yield ("delta", {"text": res["response"]})
            elif evt_name == "error":
                err_msg = evt.get("message") or evt.get("error") or str(evt)
                yield ("error", {"message": str(err_msg)})

        await proc.wait()
        await stderr_task

        if proc.returncode != 0 and not emitted_any:
            tail = "\n".join(stderr_lines[-8:]) if stderr_lines else f"Code retour {proc.returncode}"
            hint = ""
            if any(w in tail.lower() for w in ("auth", "login", "oauth")):
                hint = " (Lancez `agy login` dans un terminal pour renouveler la session.)"
            yield ("error", {"message": f"Antigravity CLI a échoué : {tail}{hint}"})
        else:
            yield ("llm_done", {"provider": "agy", "model": used_model, "stats": result_stats})
    except asyncio.CancelledError:
        if proc.returncode is None:
            proc.terminate()
        raise
    finally:
        if not stderr_task.done():
            stderr_task.cancel()


async def _stream_claude_cli(
    system_prompt: str,
    user_prompt: str,
    model: str | None,
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    cmd_base = find_claude_cmd()
    if not cmd_base:
        yield (
            "error",
            {
                "message": (
                    "Claude Code CLI (`claude`) introuvable. Installez-le (`npm i -g @anthropic-ai/claude-code`) "
                    "puis connectez-vous via `claude login`, ou utilisez l'option 'Anthropic API (Claude)'."
                )
            },
        )
        return

    CLI_WORK_DIR.mkdir(parents=True, exist_ok=True)
    cmd = [
        *cmd_base,
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--tools",
        "",
    ]
    if system_prompt:
        cmd.extend(["--append-system-prompt", system_prompt[:8000]])
    if model and model not in {"auto", "default"}:
        cmd.extend(["--model", model])

    env = os.environ.copy()
    env.setdefault("NO_COLOR", "1")
    creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(CLI_WORK_DIR),
            env=env,
            creationflags=creationflags,
        )
    except Exception as exc:
        yield ("error", {"message": f"Impossible de lancer Claude CLI : {exc}"})
        return

    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    # Pass full prompt through stdin to bypass Windows 32 KB command-line limit
    proc.stdin.write(user_prompt.encode("utf-8"))
    await proc.stdin.drain()
    proc.stdin.close()

    stderr_lines: list[str] = []

    async def _drain_stderr() -> None:
        while True:
            raw = await proc.stderr.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").strip()
            if line:
                stderr_lines.append(line)

    stderr_task = asyncio.create_task(_drain_stderr())
    emitted_any = False
    used_model = model if (model and model not in {"auto", "default"}) else "Claude CLI"
    result_stats: dict[str, Any] = {}

    try:
        yield ("meta", {"provider": "claude_cli", "provider_label": "Claude CLI", "model": used_model})
        while True:
            raw_line = await proc.stdout.readline()
            if not raw_line:
                break
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line or not line.startswith("{"):
                continue
            try:
                evt = json.loads(line)
            except json.JSONDecodeError:
                continue

            etype = evt.get("type")
            if etype == "system" and evt.get("model"):
                used_model = str(evt["model"])
                yield ("meta", {"provider": "claude_cli", "provider_label": "Claude CLI", "model": used_model})
            elif etype == "stream_event":
                inner = evt.get("event") or {}
                if inner.get("type") == "content_block_delta":
                    delta = inner.get("delta") or {}
                    if delta.get("type") == "text_delta" and delta.get("text"):
                        emitted_any = True
                        yield ("delta", {"text": str(delta["text"])})
            elif etype == "assistant" and not emitted_any:
                msg = evt.get("message") or {}
                for block in msg.get("content") or []:
                    if isinstance(block, dict) and block.get("type") == "text" and block.get("text"):
                        emitted_any = True
                        yield ("delta", {"text": str(block["text"])})
            elif etype == "result":
                if isinstance(evt.get("usage"), dict):
                    result_stats = evt["usage"]
                if evt.get("is_error"):
                    yield ("error", {"message": str(evt.get("result") or "Erreur Claude CLI")})
                elif not emitted_any and isinstance(evt.get("result"), str) and evt["result"]:
                    emitted_any = True
                    yield ("delta", {"text": evt["result"]})

        await proc.wait()
        await stderr_task
        if proc.returncode != 0 and not emitted_any:
            tail = "\n".join(stderr_lines[-8:]) if stderr_lines else f"Code retour {proc.returncode}"
            yield ("error", {"message": f"Claude CLI a échoué : {tail}"})
        else:
            yield ("llm_done", {"provider": "claude_cli", "model": used_model, "stats": result_stats})
    except asyncio.CancelledError:
        if proc.returncode is None:
            proc.terminate()
        raise
    finally:
        if not stderr_task.done():
            stderr_task.cancel()


async def _stream_gemini_cli(
    context_text: str,
    model: str | None,
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    cmd_base = find_gemini_cli_cmd()
    if not cmd_base:
        yield ("error", {"message": "Gemini CLI (`gemini`) introuvable dans le PATH."})
        return

    CLI_WORK_DIR.mkdir(parents=True, exist_ok=True)
    cmd = [*cmd_base, "--output-format", "stream-json"]
    if model and model not in {"auto", "default"}:
        cmd.extend(["-m", model])

    env = os.environ.copy()
    env.setdefault("NO_COLOR", "1")
    creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(CLI_WORK_DIR),
            env=env,
            creationflags=creationflags,
        )
    except Exception as exc:
        yield ("error", {"message": f"Impossible de lancer Gemini CLI : {exc}"})
        return

    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    proc.stdin.write(context_text.encode("utf-8"))
    await proc.stdin.drain()
    proc.stdin.close()

    stderr_lines: list[str] = []

    async def _drain_stderr() -> None:
        while True:
            raw = await proc.stderr.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").strip()
            if line:
                stderr_lines.append(line)

    stderr_task = asyncio.create_task(_drain_stderr())
    emitted_any = False
    used_model = model if (model and model not in {"auto", "default"}) else "Gemini CLI"
    result_stats: dict[str, Any] = {}

    try:
        yield ("meta", {"provider": "gemini_cli", "provider_label": "Gemini CLI", "model": used_model})
        while True:
            raw_line = await proc.stdout.readline()
            if not raw_line:
                break
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            if not line.startswith("{"):
                continue
            try:
                evt = json.loads(line)
            except json.JSONDecodeError:
                continue
            etype = evt.get("type") or evt.get("event")
            if etype == "init" and evt.get("model"):
                used_model = str(evt["model"])
                yield ("meta", {"provider": "gemini_cli", "provider_label": "Gemini CLI", "model": used_model})
            elif etype == "message" and evt.get("role") == "assistant":
                content = evt.get("content")
                if isinstance(content, str) and content:
                    emitted_any = True
                    yield ("delta", {"text": content})
            elif etype == "result":
                if isinstance(evt.get("stats"), dict):
                    result_stats = evt["stats"]
                if evt.get("status") == "error":
                    yield ("error", {"message": str(evt.get("error") or "Erreur Gemini CLI")})
            elif etype == "error":
                yield ("error", {"message": str(evt.get("message") or evt)})

        await proc.wait()
        await stderr_task
        if proc.returncode != 0 and not emitted_any:
            tail = "\n".join(stderr_lines[-8:]) if stderr_lines else f"Code retour {proc.returncode}"
            yield ("error", {"message": f"Gemini CLI a échoué : {tail}"})
        else:
            yield ("llm_done", {"provider": "gemini_cli", "model": used_model, "stats": result_stats})
    except asyncio.CancelledError:
        if proc.returncode is None:
            proc.terminate()
        raise
    finally:
        if not stderr_task.done():
            stderr_task.cancel()


async def _stream_anthropic_api(
    system_prompt: str,
    user_prompt: str,
    model: str | None,
    api_key: str,
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    if not api_key:
        yield (
            "error",
            {"message": "Clé API Anthropic manquante. Renseignez-la dans Paramètres → Fournisseur IA."},
        )
        return

    chosen_model = (model if model and model not in {"auto", "default"} else "claude-sonnet-4-5")
    yield ("meta", {"provider": "anthropic", "provider_label": "Claude API", "model": chosen_model})

    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    payload = {
        "model": chosen_model,
        "max_tokens": 4096,
        "stream": True,
        "system": system_prompt,
        "messages": [{"role": "user", "content": user_prompt}],
    }
    stats: dict[str, Any] = {}

    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=15.0)) as client:
            async with client.stream(
                "POST", "https://api.anthropic.com/v1/messages", headers=headers, json=payload
            ) as resp:
                if resp.status_code >= 400:
                    err_body = (await resp.aread()).decode("utf-8", errors="replace")
                    yield ("error", {"message": f"Anthropic API HTTP {resp.status_code} : {err_body[:400]}"})
                    return
                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if not raw or raw == "[DONE]":
                        continue
                    try:
                        evt = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    etype = evt.get("type")
                    if etype == "content_block_delta":
                        delta = evt.get("delta") or {}
                        if delta.get("type") == "text_delta" and delta.get("text"):
                            yield ("delta", {"text": str(delta["text"])})
                    elif etype == "message_delta" and isinstance(evt.get("usage"), dict):
                        stats.update(evt["usage"])
                    elif etype == "message_start":
                        msg_usage = (evt.get("message") or {}).get("usage")
                        if isinstance(msg_usage, dict):
                            stats.update(msg_usage)
                    elif etype == "error":
                        err_obj = evt.get("error") or {}
                        yield ("error", {"message": str(err_obj.get("message") or evt)})
                        return
        yield ("llm_done", {"provider": "anthropic", "model": chosen_model, "stats": stats})
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        yield ("error", {"message": f"Erreur réseau Anthropic API : {exc}"})


async def _stream_openai_compat(
    system_prompt: str,
    user_prompt: str,
    model: str | None,
    api_key: str,
    base_url: str,
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    url_base = (base_url or "https://api.openai.com/v1").rstrip("/")
    is_local = "127.0.0.1" in url_base or "localhost" in url_base
    if not api_key and not is_local:
        yield (
            "error",
            {"message": "Clé API manquante pour le fournisseur OpenAI/Compatible. Configurez-la dans Paramètres."},
        )
        return

    chosen_model = model if model and model not in {"auto", "default"} else "gpt-4.1-mini"
    yield ("meta", {"provider": "openai_compat", "provider_label": "OpenAI / Compat", "model": chosen_model})

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    payload = {
        "model": chosen_model,
        "stream": True,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }

    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(120.0, connect=15.0),
            trust_env=not is_local,
        ) as client:
            async with client.stream(
                "POST", f"{url_base}/chat/completions", headers=headers, json=payload
            ) as resp:
                if resp.status_code >= 400:
                    err_body = (await resp.aread()).decode("utf-8", errors="replace")
                    yield ("error", {"message": f"API HTTP {resp.status_code} : {err_body[:400]}"})
                    return
                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if raw == "[DONE]":
                        break
                    try:
                        evt = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    choices = evt.get("choices") or []
                    if choices:
                        delta = (choices[0].get("delta") or {}).get("content")
                        if isinstance(delta, str) and delta:
                            yield ("delta", {"text": delta})
        yield ("llm_done", {"provider": "openai_compat", "model": chosen_model, "stats": {}})
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        yield ("error", {"message": f"Erreur réseau OpenAI/Compatible : {exc}"})


async def _stream_ollama(
    system_prompt: str,
    user_prompt: str,
    model: str | None,
    base_url: str,
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    url_base = (base_url or "http://127.0.0.1:11434").rstrip("/")
    chosen_model = (model or "").strip()
    if not chosen_model or chosen_model in {"auto", "default"}:
        ok, models = await _probe_ollama_models(url_base)
        if not ok or not models:
            yield (
                "error",
                {
                    "message": (
                        "Ollama ne répond pas ou aucun modèle n'est installé. "
                        "Lancez Ollama puis `ollama pull mistral-nemo` (ou `qwen2.5:7b`)."
                    )
                },
            )
            return
        chosen_model = models[0]["id"]

    yield ("meta", {"provider": "ollama", "provider_label": "Ollama (Local)", "model": chosen_model})
    payload = {
        "model": chosen_model,
        "stream": True,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }

    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(180.0, connect=10.0),
            trust_env=False,
        ) as client:
            async with client.stream("POST", f"{url_base}/api/chat", json=payload) as resp:
                if resp.status_code >= 400:
                    err_body = (await resp.aread()).decode("utf-8", errors="replace")
                    yield ("error", {"message": f"Ollama HTTP {resp.status_code} : {err_body[:400]}"})
                    return
                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    try:
                        evt = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if evt.get("error"):
                        yield ("error", {"message": str(evt["error"])})
                        return
                    msg = evt.get("message") or {}
                    content = msg.get("content")
                    if isinstance(content, str) and content:
                        yield ("delta", {"text": content})
                    if evt.get("done"):
                        break
        yield ("llm_done", {"provider": "ollama", "model": chosen_model, "stats": {}})
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        yield ("error", {"message": f"Impossible de joindre Ollama ({url_base}) : {exc}"})


async def stream_llm_answer(
    provider_id: str | None,
    model: str | None,
    system_prompt: str,
    user_prompt: str,
    combined_prompt: str,
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    """Dispatch streaming generation to the active or requested LLM provider."""
    cfg = load_llm_config()
    pid = (provider_id or cfg.get("active_provider") or "agy").strip().lower()
    if pid not in PROVIDER_METADATA:
        pid = "agy"

    p_cfg = (cfg.get("providers") or {}).get(pid) or {}
    effective_model = (model or p_cfg.get("model") or cfg.get("active_model") or "auto").strip()

    if pid == "agy":
        async for item in _stream_agy(combined_prompt, effective_model):
            yield item
    elif pid == "claude_cli":
        async for item in _stream_claude_cli(system_prompt, user_prompt, effective_model):
            yield item
    elif pid == "gemini_cli":
        async for item in _stream_gemini_cli(combined_prompt, effective_model):
            yield item
    elif pid == "anthropic":
        key = _get_effective_api_key("anthropic", cfg)
        async for item in _stream_anthropic_api(system_prompt, user_prompt, effective_model, key):
            yield item
    elif pid == "openai_compat":
        key = _get_effective_api_key("openai_compat", cfg)
        base_url = str(p_cfg.get("base_url") or PROVIDER_METADATA["openai_compat"]["default_base_url"])
        async for item in _stream_openai_compat(system_prompt, user_prompt, effective_model, key, base_url):
            yield item
    elif pid == "ollama":
        base_url = str(p_cfg.get("base_url") or PROVIDER_METADATA["ollama"]["default_base_url"])
        async for item in _stream_ollama(system_prompt, user_prompt, effective_model, base_url):
            yield item
    else:
        yield ("error", {"message": f"Fournisseur inconnu : {pid}"})
