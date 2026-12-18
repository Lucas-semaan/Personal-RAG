"""100 % silent native Python synchronization engine (SharePoint mirror + Outlook + Qdrant + LightRAG).

Replaces PowerShell execution so scheduled tasks and in-app syncs NEVER flash a CMD/PowerShell popup.
Can be run directly via `pythonw.exe -m local_doc_rag.sync_engine` or called in-process from `web_app.py`.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .config import PROJECT_ROOT, Settings, load_settings
from .knowledge_graph import rebuild_knowledge_graph
from .sources_manager import detect_rag_base_dir, get_sources_txt_path, parse_sources_txt
from .win_process import hidden_subprocess_kwargs, is_pid_running

logger = logging.getLogger("local_doc_rag.sync_engine")

ALLOWED_ROBOCOPY_PATTERNS: tuple[str, ...] = (
    "*.docx",
    "*.pptx",
    "*.pdf",
    "*.xlsx",
    "*.xls",
    "*.csv",
    "*.eml",
    "*.msg",
)

MAX_LOG_BYTES = 5 * 1024 * 1024  # 5 MB automatic rotation
_STATUS_LOCK = threading.Lock()
_IN_PROCESS_LOCK = threading.Lock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sync_log_path(settings: Settings) -> Path:
    return detect_rag_base_dir(settings) / "sync_rag.log"


def _sync_lock_path(settings: Settings) -> Path:
    return detect_rag_base_dir(settings) / ".sync_rag.lock"


def sync_status_path(settings: Settings) -> Path:
    return settings.data_dir / "sync_status.json"


def _rotate_log_if_needed(log_path: Path) -> None:
    try:
        if log_path.exists() and log_path.stat().st_size > MAX_LOG_BYTES:
            backup = log_path.with_suffix(".log.1")
            if backup.exists():
                backup.unlink(missing_ok=True)
            log_path.rename(backup)
    except Exception:
        pass


def _append_log(log_path: Path, message: str) -> str:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {message}"
    try:
        _rotate_log_if_needed(log_path)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass
    return line


def read_sync_status(settings: Settings) -> dict[str, Any]:
    path = sync_status_path(settings)
    default = {
        "running": False,
        "mode": None,
        "stage": "idle",
        "message": "Aucune synchronisation en cours",
        "progress_pct": 0,
        "started_at": None,
        "finished_at": None,
        "last_success": None,
        "last_error": None,
        "summary": None,
        "recent_logs": [],
        "pid": None,
    }
    if not path.exists():
        return default
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return default
        merged = {**default, **data}
        # Reconcile stale running state if PID died
        if merged.get("running") and merged.get("pid"):
            try:
                pid_val = int(merged["pid"])
                if pid_val != os.getpid() and not is_pid_running(pid_val):
                    merged["running"] = False
                    merged["stage"] = "idle"
                    merged["message"] = "Synchronisation précédente interrompue"
            except Exception:
                pass
        return merged
    except Exception:
        return default


def _write_sync_status(settings: Settings, patch: dict[str, Any]) -> dict[str, Any]:
    with _STATUS_LOCK:
        cur = read_sync_status(settings)
        cur.update(patch)
        if "recent_logs" in cur and isinstance(cur["recent_logs"], list):
            cur["recent_logs"] = cur["recent_logs"][-80:]
        path = sync_status_path(settings)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
        return cur


def _acquire_file_lock(lock_path: Path) -> bool:
    if lock_path.exists():
        try:
            raw = lock_path.read_text(encoding="utf-8", errors="replace")
            pid = 0
            for token in raw.split():
                if token.startswith("PID="):
                    pid = int(token.split("=", 1)[1])
                    break
            if pid and is_pid_running(pid):
                return False
            # Stale lock from dead process or old PowerShell run
            age_min = (time.time() - lock_path.stat().st_mtime) / 60.0
            if not pid and age_min < 15:
                return False
            lock_path.unlink(missing_ok=True)
        except Exception:
            lock_path.unlink(missing_ok=True)
    try:
        lock_path.write_text(f"PID={os.getpid()} Started={_now_iso()}\n", encoding="utf-8")
        return True
    except Exception:
        return False


def _release_file_lock(lock_path: Path) -> None:
    try:
        lock_path.unlink(missing_ok=True)
    except Exception:
        pass


def run_sharepoint_mirror(
    settings: Settings,
    *,
    log_cb: Callable[[str], None] | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """One-way mirror of Sources.txt folders into Bibliotheque/ using silent robocopy (0 console window)."""
    base_dir = detect_rag_base_dir(settings)
    sources_file = get_sources_txt_path(settings)
    mirror_dir = base_dir / "Bibliotheque"
    mirror_dir.mkdir(parents=True, exist_ok=True)

    summary: dict[str, Any] = {
        "sources_total": 0,
        "sources_synced": 0,
        "sources_missing": 0,
        "errors": [],
        "removed_dirs": [],
    }

    if not sources_file.exists():
        msg = f"Fichier Sources.txt introuvable ({sources_file}) — étape miroir ignorée."
        if log_cb:
            log_cb(msg)
        return summary

    entries = [e for e in parse_sources_txt(sources_file) if e.get("enabled", True)]
    summary["sources_total"] = len(entries)
    expected_dests: set[str] = set()

    for idx, entry in enumerate(entries, start=1):
        src_str = str(entry["path"]).strip()
        src = Path(src_str)
        excludes: list[str] = list(entry.get("excludes") or [])

        if not src.exists() or not src.is_dir():
            summary["sources_missing"] += 1
            msg = f"Dossier source introuvable (ignoré) : {src_str}"
            if log_cb:
                log_cb(f"ATTENTION : {msg}")
            continue

        leaf_name = src.name or "Source"
        if leaf_name.lower() in expected_dests:
            parent_name = src.parent.name or "Parent"
            leaf_name = f"{parent_name}__{leaf_name}"
        expected_dests.add(leaf_name.lower())

        dst = mirror_dir / leaf_name
        dst.mkdir(parents=True, exist_ok=True)

        if progress_cb:
            progress_cb(
                {
                    "stage": "mirror",
                    "current": idx,
                    "total": max(1, len(entries)),
                    "message": f"Miroir SharePoint ({idx}/{len(entries)}) : {leaf_name}",
                    "file_name": leaf_name,
                }
            )
        if log_cb:
            log_cb(f"Miroir sens unique : {leaf_name} (exclusions : {len(excludes)})")

        if sys.platform == "win32" and shutil.which("robocopy"):
            cmd = [
                "robocopy.exe",
                str(src),
                str(dst),
                *ALLOWED_ROBOCOPY_PATTERNS,
                "/S",
                "/PURGE",
                "/XF",
                "~$*",
                "/R:2",
                "/W:3",
                "/MT:4",
                "/NP",
                "/NFL",
                "/NDL",
                "/NJH",
                "/NJS",
            ]
            if excludes:
                cmd.append("/XD")
                cmd.extend(excludes)
            proc = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                **hidden_subprocess_kwargs(),
            )
            rc = proc.returncode
            if rc >= 8:
                err = f"Erreur robocopy (code {rc}) sur {leaf_name}"
                summary["errors"].append(err)
                if log_cb:
                    log_cb(f"ERREUR : {err}")
            else:
                summary["sources_synced"] += 1
                if log_cb:
                    log_cb(f"OK ({leaf_name}, code robocopy={rc})")
        else:
            # Cross-platform pure Python fallback
            allowed_exts = {p.lstrip("*").lower() for p in ALLOWED_ROBOCOPY_PATTERNS}
            excl_norms = {os.path.normcase(os.path.abspath(e)) for e in excludes}
            for root_dir, dirnames, filenames in os.walk(src):
                rp = Path(root_dir)
                dirnames[:] = [
                    d
                    for d in dirnames
                    if os.path.normcase(os.path.abspath(str(rp / d))) not in excl_norms
                ]
                rel = rp.relative_to(src)
                target_dir = dst / rel
                for fname in filenames:
                    if fname.startswith("~$"):
                        continue
                    fp = rp / fname
                    if fp.suffix.lower() not in allowed_exts:
                        continue
                    target_dir.mkdir(parents=True, exist_ok=True)
                    tp = target_dir / fname
                    if not tp.exists() or abs(tp.stat().st_mtime - fp.stat().st_mtime) > 1.0:
                        shutil.copy2(fp, tp)
            summary["sources_synced"] += 1
            if log_cb:
                log_cb(f"OK ({leaf_name})")

    # Cleanup mirror directories removed from Sources.txt (preserve _Imports_Manuels)
    for child in mirror_dir.iterdir():
        if not child.is_dir():
            continue
        if child.name == "_Imports_Manuels":
            continue
        if child.name.lower() not in expected_dests:
            try:
                shutil.rmtree(child)
                summary["removed_dirs"].append(child.name)
                if log_cb:
                    log_cb(f"Suppression du dossier retiré de Sources.txt : {child.name}")
            except Exception as exc:
                summary["errors"].append(f"Suppression {child.name}: {exc}")

    return summary


def run_sync_pipeline(
    settings: Settings | None = None,
    *,
    mode: str = "full",  # quick | force | outlook | full | mirror
    store: Any = None,
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
    log_callback: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run the requested silent sync pipeline in-process with lock, status file & log rotation."""
    cfg = settings or load_settings()
    log_path = _sync_log_path(cfg)
    lock_path = _sync_lock_path(cfg)

    if not _IN_PROCESS_LOCK.acquire(blocking=False):
        return {"status": "busy", "message": "Une synchronisation est déjà en cours."}

    if not _acquire_file_lock(lock_path):
        _IN_PROCESS_LOCK.release()
        return {"status": "busy", "message": "Une synchronisation externe est déjà en cours."}

    started_at = _now_iso()
    t0 = time.perf_counter()
    recent_logs: list[str] = []

    def _log(msg: str) -> None:
        formatted = _append_log(log_path, msg)
        recent_logs.append(formatted)
        if log_callback:
            log_callback(msg)

    def _prog(payload: dict[str, Any]) -> None:
        pct = 0
        if payload.get("total") and payload.get("current") is not None:
            pct = min(100, int(round((payload["current"] / max(1, payload["total"])) * 100)))
        elif payload.get("progress_pct") is not None:
            pct = int(payload["progress_pct"])
        _write_sync_status(
            cfg,
            {
                "running": True,
                "mode": mode,
                "stage": payload.get("stage", "running"),
                "message": payload.get("message", "Synchronisation en cours…"),
                "progress_pct": pct,
                "recent_logs": recent_logs[-60:],
                "pid": os.getpid(),
            },
        )
        if progress_callback:
            progress_callback(payload)

    _write_sync_status(
        cfg,
        {
            "running": True,
            "mode": mode,
            "stage": "starting",
            "message": f"Démarrage de la synchronisation ({mode})…",
            "progress_pct": 5,
            "started_at": started_at,
            "last_error": None,
            "recent_logs": [],
            "pid": os.getpid(),
        },
    )

    result: dict[str, Any] = {
        "status": "ok",
        "mode": mode,
        "started_at": started_at,
        "mirror": None,
        "outlook_export": None,
        "index_sync": None,
        "knowledge_graph": None,
        "elapsed_seconds": 0.0,
    }

    try:
        _log(f"=== Début synchronisation silencieuse ({mode}) ===")

        # 1. SharePoint / OneDrive Mirror
        if mode in {"full", "mirror"}:
            _prog({"stage": "mirror", "progress_pct": 10, "message": "Miroir SharePoint / OneDrive en cours…"})
            result["mirror"] = run_sharepoint_mirror(cfg, log_cb=_log, progress_cb=_prog)

        # 2. Outlook Classic read-only export + pruning
        if mode in {"full", "outlook"}:
            _prog({"stage": "outlook", "progress_pct": 35, "message": "Synchronisation des mails Outlook…"})
            try:
                from .outlook_sync import sync_outlook_to_dir

                ol_res = sync_outlook_to_dir(settings=cfg, force=False)
                result["outlook_export"] = ol_res
                pruned = ol_res.get("pruned_deleted", 0)
                pruned_txt = f", -{pruned} purgé(s)" if pruned else ""
                _log(
                    f"Outlook : +{ol_res.get('exported_new', 0)} nouveau(x){pruned_txt}, "
                    f"{ol_res.get('skipped_existing', 0)} déjà exporté(s)."
                )
            except Exception as exc:
                _log(f"ATTENTION Outlook ignoré ({exc})")
                result["outlook_export"] = {"error": str(exc)}

        # 3. Qdrant CPU Hybrid Indexing
        if mode in {"full", "outlook", "quick", "force"}:
            _prog({"stage": "index", "progress_pct": 55, "message": "Indexation vectorielle Qdrant CPU…"})
            own_store = store is None
            active_store = store
            if active_store is None:
                from .store import LocalDocStore

                active_store = LocalDocStore(cfg)
            try:
                idx_res = active_store.sync(
                    force=(mode == "force"),
                    progress_callback=lambda p: _prog(
                        {
                            **p,
                            "stage": p.get("stage", "index"),
                        }
                    ),
                )
                result["index_sync"] = idx_res
                _log(
                    f"Qdrant : +{idx_res.get('files_added', 0)} ajout(s), "
                    f"~{idx_res.get('files_updated', 0)} maj, "
                    f"-{idx_res.get('files_deleted', 0)} suppr. "
                    f"({idx_res.get('total_indexed_files', 0)} fichiers, {idx_res.get('elapsed_seconds', 0)} s)."
                )
            finally:
                if own_store:
                    active_store.close_cached_client()

            # 4. LightRAG Knowledge Graph rebuild
            _prog({"stage": "graph", "progress_pct": 92, "message": "Mise à jour du graphe de connaissances…"})
            try:
                g_res = rebuild_knowledge_graph(cfg)
                result["knowledge_graph"] = g_res
                _log(
                    f"Graphe LightRAG : {g_res.get('total_nodes', 0)} nœuds, "
                    f"{g_res.get('total_edges', 0)} relations ({g_res.get('elapsed_ms', 0)} ms)."
                )
            except Exception as exc:
                _log(f"ATTENTION graphe LightRAG : {exc}")

        elapsed = round(time.perf_counter() - t0, 2)
        result["elapsed_seconds"] = elapsed
        finished_at = _now_iso()
        result["finished_at"] = finished_at
        _log(f"=== Fin synchronisation silencieuse ({mode}) en {elapsed} s ===")

        _write_sync_status(
            cfg,
            {
                "running": False,
                "mode": mode,
                "stage": "done",
                "message": f"Synchronisation terminée en {elapsed} s",
                "progress_pct": 100,
                "finished_at": finished_at,
                "last_success": finished_at,
                "last_error": None,
                "summary": result,
                "recent_logs": recent_logs[-60:],
                "pid": None,
            },
        )
        return result
    except Exception as exc:
        elapsed = round(time.perf_counter() - t0, 2)
        _log(f"ERREUR synchronisation ({mode}) : {exc}")
        _write_sync_status(
            cfg,
            {
                "running": False,
                "mode": mode,
                "stage": "error",
                "message": f"Erreur : {exc}",
                "progress_pct": 0,
                "finished_at": _now_iso(),
                "last_error": str(exc),
                "recent_logs": recent_logs[-60:],
                "pid": None,
            },
        )
        raise
    finally:
        _release_file_lock(lock_path)
        _IN_PROCESS_LOCK.release()


def get_scheduled_tasks_info() -> dict[str, Any]:
    """Inspect Windows Scheduled Tasks related to RAG sync via native COM Schedule.Service (< 50 ms, 0 subprocess)."""
    if sys.platform != "win32":
        return {"supported": False, "tasks": []}
    try:
        import pythoncom  # type: ignore[import-not-found]
        import win32com.client  # type: ignore[import-not-found]
    except ImportError:
        return {"supported": True, "tasks": [], "error": "pywin32 non disponible"}

    pythoncom.CoInitialize()
    try:
        svc = win32com.client.Dispatch("Schedule.Service")
        svc.Connect()
        state_map = {0: "Unknown", 1: "Disabled", 2: "Queued", 3: "Ready", 4: "Running"}
        found: list[dict[str, Any]] = []

        def _walk_folder(folder: Any) -> None:
            try:
                for task in folder.GetTasks(0):
                    tname = str(task.Name or "")
                    actions_txt: list[str] = []
                    try:
                        for act in task.Definition.Actions:
                            if getattr(act, "Type", -1) == 0:  # TASK_ACTION_EXEC
                                exe = str(getattr(act, "Path", "") or "")
                                arg = str(getattr(act, "Arguments", "") or "")
                                actions_txt.append(f"{exe} {arg}".strip())
                    except Exception:
                        pass
                    joined_act = "; ".join(actions_txt)
                    hay = f"{tname} {joined_act}".lower()
                    if any(k in hay for k in ("sync_rag", "local_doc_rag", "personal-rag", "personalrag", "rag_ifpc", "rag ifpc")):
                        act_l = joined_act.lower()
                        is_silent = ("pythonw.exe" in act_l or "wscript.exe" in act_l) and "powershell" not in act_l and "cmd.exe" not in act_l
                        found.append(
                            {
                                "Name": tname,
                                "Path": str(task.Path or ""),
                                "State": state_map.get(int(task.State), str(task.State)),
                                "Action": joined_act,
                                "is_silent": is_silent,
                            }
                        )
            except Exception:
                pass
            try:
                for sub in folder.GetFolders(0):
                    # Skip Microsoft system folders for speed
                    if str(sub.Name or "").lower() == "microsoft":
                        continue
                    _walk_folder(sub)
            except Exception:
                pass

        _walk_folder(svc.GetFolder("\\"))
        del svc
        return {"supported": True, "tasks": found}
    except Exception as exc:
        return {"supported": True, "tasks": [], "error": str(exc)}
    finally:
        pythoncom.CoUninitialize()


def migrate_scheduled_task_silent(interval_minutes: int = 60) -> dict[str, Any]:
    """Create or migrate Windows Scheduled Task via native COM Schedule.Service to run pythonw.exe (0 popup)."""
    if sys.platform != "win32":
        return {"status": "unsupported", "message": "Planificateur Windows uniquement."}

    pythonw = PROJECT_ROOT / ".venv" / "Scripts" / "pythonw.exe"
    if not pythonw.exists():
        return {"status": "error", "message": f"pythonw.exe introuvable : {pythonw}"}

    try:
        import pythoncom  # type: ignore[import-not-found]
        import win32com.client  # type: ignore[import-not-found]
    except ImportError:
        return {"status": "error", "message": "pywin32 non disponible."}

    interval_minutes = max(15, min(720, int(interval_minutes)))
    existing_tasks = get_scheduled_tasks_info().get("tasks") or []
    migrated_names: list[str] = []

    pythoncom.CoInitialize()
    try:
        svc = win32com.client.Dispatch("Schedule.Service")
        svc.Connect()
        root = svc.GetFolder("\\")

        TASK_CREATE_OR_UPDATE = 6
        TASK_LOGON_INTERACTIVE_TOKEN = 3
        TASK_ACTION_EXEC = 0

        if existing_tasks:
            for t in existing_tasks:
                tpath = str(t.get("Path") or "")
                tname = str(t.get("Name") or "")
                folder_path = tpath.rsplit("\\", 1)[0] or "\\"
                folder = svc.GetFolder(folder_path)
                reg_task = folder.GetTask(tname)
                defn = reg_task.Definition
                defn.Actions.Clear()
                act = defn.Actions.Create(TASK_ACTION_EXEC)
                act.Path = str(pythonw)
                act.Arguments = "-m local_doc_rag.sync_engine --mode full"
                act.WorkingDirectory = str(PROJECT_ROOT)
                defn.Settings.DisallowStartIfOnBatteries = False
                defn.Settings.StopIfGoingOnBatteries = False
                defn.Settings.StartWhenAvailable = True
                folder.RegisterTaskDefinition(
                    tname,
                    defn,
                    TASK_CREATE_OR_UPDATE,
                    "",
                    "",
                    TASK_LOGON_INTERACTIVE_TOKEN,
                )
                migrated_names.append(tname)
        else:
            tname = "PersonalRAG_Sync_Silencieuse"
            defn = svc.NewTask(0)
            defn.RegistrationInfo.Description = "Synchronisation silencieuse Personal-RAG (0 popup CMD/PowerShell)"
            defn.Settings.Enabled = True
            defn.Settings.DisallowStartIfOnBatteries = False
            defn.Settings.StopIfGoingOnBatteries = False
            defn.Settings.StartWhenAvailable = True
            defn.Settings.MultipleInstances = 2  # IgnoreNew

            # Daily trigger with repetition every interval_minutes
            trig = defn.Triggers.Create(2)  # TASK_TRIGGER_DAILY
            trig.StartBoundary = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
            trig.DaysInterval = 1
            trig.Repetition.Interval = f"PT{interval_minutes}M"
            trig.Repetition.Duration = "P1D"

            act = defn.Actions.Create(TASK_ACTION_EXEC)
            act.Path = str(pythonw)
            act.Arguments = "-m local_doc_rag.sync_engine --mode full"
            act.WorkingDirectory = str(PROJECT_ROOT)

            root.RegisterTaskDefinition(
                tname,
                defn,
                TASK_CREATE_OR_UPDATE,
                "",
                "",
                TASK_LOGON_INTERACTIVE_TOKEN,
            )
            migrated_names.append(tname)

        del root
        del svc
        return {
            "status": "ok",
            "tasks": migrated_names,
            "executable": str(pythonw),
            "arguments": "-m local_doc_rag.sync_engine --mode full",
            "message": f"Tâche(s) Windows configurée(s) en mode 100 % silencieux : {', '.join(migrated_names)}",
        }
    except Exception as exc:
        return {"status": "error", "message": f"Échec configuration tâche Windows : {exc}"}
    finally:
        pythoncom.CoUninitialize()


def _ensure_silent_stdio() -> None:
    if sys.stdout is None or sys.stderr is None:
        log_path = PROJECT_ROOT / "data" / "sync_engine_stderr.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(log_path, "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = fh
        if sys.stderr is None:
            sys.stderr = fh


def main() -> None:
    _ensure_silent_stdio()
    parser = argparse.ArgumentParser(description="Synchronisation silencieuse Personal-RAG (0 popup).")
    parser.add_argument(
        "--mode",
        choices=["full", "quick", "outlook", "mirror", "force"],
        default="full",
        help="Mode de synchronisation (defaut: full).",
    )
    parser.add_argument("--task-status", action="store_true", help="Affiche les tâches planifiées Windows liées.")
    parser.add_argument(
        "--migrate-task",
        action="store_true",
        help="Migre/crée la tâche planifiée Windows pour utiliser pythonw.exe (0 popup).",
    )
    parser.add_argument("--interval", type=int, default=60, help="Intervalle en minutes si création de tâche.")
    args = parser.parse_args()

    if args.task_status:
        print(json.dumps(get_scheduled_tasks_info(), ensure_ascii=False, indent=2))
        return
    if args.migrate_task:
        print(json.dumps(migrate_scheduled_task_silent(args.interval), ensure_ascii=False, indent=2))
        return

    res = run_sync_pipeline(mode=args.mode)
    if sys.stdout and hasattr(sys.stdout, "isatty") and sys.stdout.isatty():
        print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
