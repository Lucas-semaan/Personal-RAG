"""Automations en arriere-plan : veille temps reel (watchdog) + synchro Outlook periodique."""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .config import Settings
from .knowledge_graph import rebuild_knowledge_graph
from .parsers import DOC_EXTENSIONS, MAIL_EXTENSIONS, TEXT_MAIL_EXTENSIONS

logger = logging.getLogger("local_doc_rag.automation")

_WATCHED_EXTS = set(DOC_EXTENSIONS) | set(MAIL_EXTENSIONS) | set(TEXT_MAIL_EXTENSIONS)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class BackgroundAutomationManager:
    """Gere le file watcher watchdog (avec debounce) et le polling Outlook periodique."""

    def __init__(
        self,
        settings_getter: Callable[[], Settings],
        sync_callback: Callable[[], dict[str, Any]],
        outlook_callback: Callable[[], dict[str, Any]],
        full_sync_callback: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self._get_settings = settings_getter
        self._sync_callback = sync_callback
        self._outlook_callback = outlook_callback
        self._full_sync_callback = full_sync_callback

        self._lock = threading.RLock()
        self._observer: Any = None
        self._debounce_timer: threading.Timer | None = None
        self._poll_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._full_poll_thread: threading.Thread | None = None
        self._full_stop_event = threading.Event()

        self._watcher_enabled = False
        self._outlook_poll_minutes = 0
        self._full_sync_minutes = 0
        self._watched_dirs: list[str] = []
        self._last_auto_sync: str | None = None
        self._last_auto_outlook: str | None = None
        self._last_auto_full: str | None = None
        self._recent_events: deque[dict[str, str]] = deque(maxlen=30)
        self._running_job = False

    def _config_path(self) -> Path:
        return self._get_settings().data_dir / "automation_config.json"

    def _log_event(self, kind: str, message: str) -> None:
        self._recent_events.appendleft({"ts": _now_iso(), "kind": kind, "message": message})

    def load_config(self) -> dict[str, Any]:
        settings = self._get_settings()
        cfg = {
            "watcher_enabled": bool(settings.enable_watcher),
            "outlook_poll_minutes": int(settings.outlook_poll_minutes),
            "full_sync_minutes": 0,
        }
        p = self._config_path()
        if p.exists():
            try:
                saved = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    if "watcher_enabled" in saved:
                        cfg["watcher_enabled"] = bool(saved["watcher_enabled"])
                    if "outlook_poll_minutes" in saved:
                        cfg["outlook_poll_minutes"] = max(0, min(1440, int(saved["outlook_poll_minutes"])))
                    if "full_sync_minutes" in saved:
                        cfg["full_sync_minutes"] = max(0, min(1440, int(saved["full_sync_minutes"])))
            except Exception:
                pass
        return cfg

    def save_config(self, watcher_enabled: bool, outlook_poll_minutes: int, full_sync_minutes: int = 0) -> None:
        p = self._config_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps(
                {
                    "watcher_enabled": bool(watcher_enabled),
                    "outlook_poll_minutes": max(0, min(1440, int(outlook_poll_minutes))),
                    "full_sync_minutes": max(0, min(1440, int(full_sync_minutes))),
                },
                indent=2,
            ),
            encoding="utf-8",
        )

    def start_from_config(self) -> None:
        cfg = self.load_config()
        self.configure(
            watcher_enabled=cfg["watcher_enabled"],
            outlook_poll_minutes=cfg["outlook_poll_minutes"],
            full_sync_minutes=cfg.get("full_sync_minutes", 0),
            persist=False,
        )

    def configure(
        self,
        *,
        watcher_enabled: bool | None = None,
        outlook_poll_minutes: int | None = None,
        full_sync_minutes: int | None = None,
        persist: bool = True,
    ) -> dict[str, Any]:
        with self._lock:
            if watcher_enabled is not None:
                self._watcher_enabled = bool(watcher_enabled)
            if outlook_poll_minutes is not None:
                self._outlook_poll_minutes = max(0, min(1440, int(outlook_poll_minutes)))
            if full_sync_minutes is not None:
                self._full_sync_minutes = max(0, min(1440, int(full_sync_minutes)))
            if persist:
                self.save_config(self._watcher_enabled, self._outlook_poll_minutes, self._full_sync_minutes)

            self._restart_watcher_locked()
            self._restart_poller_locked()
            self._restart_full_poller_locked()
            return self.status()

    def _schedule_debounced_sync(self, changed_path: str) -> None:
        with self._lock:
            if self._debounce_timer is not None:
                self._debounce_timer.cancel()
            self._log_event("fs_change", f"Modification détectée : {Path(changed_path).name}")
            self._debounce_timer = threading.Timer(8.0, self._run_auto_sync)
            self._debounce_timer.daemon = True
            self._debounce_timer.start()

    def _run_auto_sync(self) -> None:
        with self._lock:
            if self._running_job:
                return
            self._running_job = True
        try:
            res = self._sync_callback()
            rebuild_knowledge_graph(self._get_settings())
            self._last_auto_sync = _now_iso()
            added = res.get("files_added", 0)
            upd = res.get("files_updated", 0)
            deleted = res.get("files_deleted", 0)
            self._log_event("auto_sync", f"Indexation auto : +{added} / ~{upd} / -{deleted}")
        except Exception as exc:
            logger.warning("Echec auto-sync watchdog : %s", exc)
            self._log_event("error", f"Auto-sync : {exc}")
        finally:
            with self._lock:
                self._running_job = False

    def _run_auto_outlook(self) -> None:
        with self._lock:
            if self._running_job:
                return
            self._running_job = True
        try:
            res = self._outlook_callback()
            rebuild_knowledge_graph(self._get_settings())
            self._last_auto_outlook = _now_iso()
            ol = res.get("outlook_export") or {}
            self._log_event(
                "auto_outlook",
                f"Outlook auto : +{ol.get('exported_new', 0)} nouveau(x), -{ol.get('pruned_deleted', 0)} purgé(s)",
            )
        except Exception as exc:
            logger.warning("Echec auto-sync Outlook : %s", exc)
            self._log_event("error", f"Outlook auto : {exc}")
        finally:
            with self._lock:
                self._running_job = False

    def _restart_watcher_locked(self) -> None:
        if self._observer is not None:
            try:
                self._observer.stop()
                self._observer.join(timeout=2.0)
            except Exception:
                pass
            self._observer = None
        self._watched_dirs = []

        if not self._watcher_enabled:
            return

        try:
            from watchdog.events import FileSystemEventHandler
            from watchdog.observers import Observer
        except ImportError:
            self._log_event("error", "watchdog non installé.")
            return

        manager = self

        class _Handler(FileSystemEventHandler):
            def on_any_event(self, event: Any) -> None:
                if getattr(event, "is_directory", False):
                    return
                src = str(getattr(event, "src_path", "") or "")
                p = Path(src)
                if p.name.startswith("~$") or p.name.startswith("."):
                    return
                if p.suffix.lower() not in _WATCHED_EXTS:
                    return
                manager._schedule_debounced_sync(src)

        settings = self._get_settings()
        observer = Observer()
        handler = _Handler()
        for d in settings.docs_dirs:
            if d.exists() and d.is_dir():
                observer.schedule(handler, str(d), recursive=True)
                self._watched_dirs.append(str(d))
        if self._watched_dirs:
            observer.daemon = True
            observer.start()
            self._observer = observer
            self._log_event("watcher", f"Veille active sur {len(self._watched_dirs)} dossier(s).")

    def _restart_poller_locked(self) -> None:
        self._stop_event.set()
        if self._poll_thread is not None and self._poll_thread.is_alive():
            self._poll_thread.join(timeout=1.5)
        self._poll_thread = None

        if self._outlook_poll_minutes <= 0:
            return

        self._stop_event = threading.Event()
        stop_ev = self._stop_event
        interval_sec = self._outlook_poll_minutes * 60

        def _loop() -> None:
            while not stop_ev.wait(timeout=interval_sec):
                self._run_auto_outlook()

        t = threading.Thread(target=_loop, daemon=True, name="rag-outlook-poller")
        t.start()
        self._poll_thread = t
        self._log_event("scheduler", f"Synchro Outlook auto toutes les {self._outlook_poll_minutes} min.")

    def _run_auto_full_sync(self) -> None:
        if self._full_sync_callback is None:
            return
        with self._lock:
            if self._running_job:
                return
            self._running_job = True
        try:
            res = self._full_sync_callback()
            self._last_auto_full = _now_iso()
            idx = res.get("index_sync") or {}
            self._log_event(
                "auto_full",
                f"Synchro complète silencieuse : +{idx.get('files_added', 0)} / ~{idx.get('files_updated', 0)} / -{idx.get('files_deleted', 0)}",
            )
        except Exception as exc:
            logger.warning("Echec synchro complete auto : %s", exc)
            self._log_event("error", f"Synchro complète auto : {exc}")
        finally:
            with self._lock:
                self._running_job = False

    def _restart_full_poller_locked(self) -> None:
        self._full_stop_event.set()
        if self._full_poll_thread is not None and self._full_poll_thread.is_alive():
            self._full_poll_thread.join(timeout=1.5)
        self._full_poll_thread = None

        if self._full_sync_minutes <= 0 or self._full_sync_callback is None:
            return

        self._full_stop_event = threading.Event()
        stop_ev = self._full_stop_event
        interval_sec = self._full_sync_minutes * 60

        def _loop() -> None:
            while not stop_ev.wait(timeout=interval_sec):
                self._run_auto_full_sync()

        t = threading.Thread(target=_loop, daemon=True, name="rag-full-sync-poller")
        t.start()
        self._full_poll_thread = t
        self._log_event("scheduler", f"Synchro complète silencieuse toutes les {self._full_sync_minutes} min.")

    def stop(self) -> None:
        with self._lock:
            self._stop_event.set()
            self._full_stop_event.set()
            if self._debounce_timer is not None:
                self._debounce_timer.cancel()
                self._debounce_timer = None
            if self._observer is not None:
                try:
                    self._observer.stop()
                    self._observer.join(timeout=2.0)
                except Exception:
                    pass
                self._observer = None

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "watcher_enabled": self._watcher_enabled,
                "watcher_active": bool(self._observer is not None and self._observer.is_alive()),
                "watched_dirs": list(self._watched_dirs),
                "outlook_poll_minutes": self._outlook_poll_minutes,
                "poller_active": bool(self._poll_thread is not None and self._poll_thread.is_alive()),
                "full_sync_minutes": self._full_sync_minutes,
                "full_poller_active": bool(self._full_poll_thread is not None and self._full_poll_thread.is_alive()),
                "last_auto_sync": self._last_auto_sync,
                "last_auto_outlook": self._last_auto_outlook,
                "last_auto_full": self._last_auto_full,
                "recent_events": list(self._recent_events),
            }
