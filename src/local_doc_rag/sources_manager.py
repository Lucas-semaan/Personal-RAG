"""Manage RAG source folders (Sources.txt + DOCS_DIRS) and manual document uploads safely."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from .config import PROJECT_ROOT, Settings

ALLOWED_UPLOAD_EXTENSIONS = {".pdf", ".docx", ".pptx", ".xlsx", ".xls", ".csv", ".eml", ".msg", ".txt", ".md"}
_SAFE_SUBFOLDER_RE = re.compile(r"[^A-Za-z0-9À-ÿ _-]+")


def detect_rag_base_dir(settings: Settings) -> Path:
    env_base = os.getenv("RAG_BASE_DIR", "").strip()
    if env_base and Path(env_base).exists():
        return Path(env_base)
    if (PROJECT_ROOT / "Sources.txt").exists() or (PROJECT_ROOT / "Bibliotheque").exists():
        return PROJECT_ROOT
    for d in settings.docs_dirs:
        if (d.parent / "Sources.txt").exists():
            return d.parent
    return settings.docs_dirs[0].parent if settings.docs_dirs else PROJECT_ROOT


def get_manual_uploads_dir(settings: Settings) -> Path:
    """Dedicated folder outside Bibliotheque/ mirror so sync_rag.ps1 NEVER purges manual imports."""
    base = detect_rag_base_dir(settings)
    return base / "Imports_Manuels"


def get_sources_txt_path(settings: Settings) -> Path:
    return detect_rag_base_dir(settings) / "Sources.txt"


def get_sync_script_path(settings: Settings) -> Path:
    return detect_rag_base_dir(settings) / "sync_rag.ps1"


def _read_text_utf8_or_ansi(path: Path) -> list[str]:
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")
    return text.splitlines()


def parse_sources_txt(path: Path) -> list[dict[str, Any]]:
    """Parse Sources.txt preserving enabled/commented state and `sauf` exclusions."""
    if not path.exists():
        return []
    entries: list[dict[str, Any]] = []
    for idx, raw_line in enumerate(_read_text_utf8_or_ansi(path)):
        stripped = raw_line.strip()
        if not stripped:
            continue
        enabled = True
        work = stripped
        if work.startswith("#"):
            # Check if it's a commented path entry (e.g. `# "C:\..."`) vs a plain comment
            after_hash = work.lstrip("#").strip()
            if not (after_hash.startswith('"') or re.match(r"^[A-Za-z]:\\", after_hash) or after_hash.startswith("\\\\")):
                continue
            enabled = False
            work = after_hash

        parts = re.split(r"\s+sauf\s+", work, flags=re.IGNORECASE)
        src_path = parts[0].strip().strip('"').strip("'")
        if not src_path:
            continue
        excludes = [p.strip().strip('"').strip("'") for p in parts[1:] if p.strip().strip('"').strip("'")]
        p_obj = Path(src_path)
        entries.append(
            {
                "id": f"src_{idx}",
                "line_index": idx,
                "path": src_path,
                "name": p_obj.name or src_path,
                "excludes": excludes,
                "enabled": enabled,
                "exists": p_obj.exists(),
                "mode": "mirror",
            }
        )
    return entries


def _format_source_line(path: str, excludes: list[str], enabled: bool) -> str:
    base = f'"{path.strip().strip(chr(34))}"'
    if excludes:
        ex_str = " ".join(f'sauf "{e.strip().strip(chr(34))}"' for e in excludes if e.strip())
        if ex_str:
            base = f"{base} {ex_str}"
    return base if enabled else f"# {base}"


def save_sources_txt(path: Path, entries: list[dict[str, Any]]) -> None:
    lines = [
        _format_source_line(
            e["path"],
            e.get("excludes") or [],
            bool(e.get("enabled", True)),
        )
        for e in entries
        if str(e.get("path", "")).strip()
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def _update_env_docs_dirs(new_dirs: list[Path]) -> list[Path]:
    """Persist DOCS_DIRS in .env and update os.environ immediately."""
    # Deduplicate preserving order (case-insensitive on Windows)
    seen: set[str] = set()
    clean_dirs: list[Path] = []
    for d in new_dirs:
        norm = os.path.normcase(os.path.abspath(str(d)))
        if norm not in seen:
            seen.add(norm)
            clean_dirs.append(Path(os.path.abspath(str(d))))

    joined = ";".join(str(d) for d in clean_dirs)
    os.environ["DOCS_DIRS"] = joined

    env_path = PROJECT_ROOT / ".env"
    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8", errors="replace").splitlines()
    else:
        lines = []

    replaced = False
    new_lines: list[str] = []
    for line in lines:
        if line.strip().startswith("DOCS_DIRS="):
            new_lines.append(f"DOCS_DIRS={joined}")
            replaced = True
        else:
            new_lines.append(line)
    if not replaced:
        new_lines.insert(0, f"DOCS_DIRS={joined}")

    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    return clean_dirs


def ensure_manual_uploads_registered(settings: Settings) -> Path:
    """Ensure Imports_Manuels exists and is registered in DOCS_DIRS."""
    uploads_dir = get_manual_uploads_dir(settings)
    uploads_dir.mkdir(parents=True, exist_ok=True)
    norm_u = os.path.normcase(os.path.abspath(str(uploads_dir)))
    current_norms = {os.path.normcase(os.path.abspath(str(d))) for d in settings.docs_dirs}
    if norm_u not in current_norms:
        _update_env_docs_dirs([*settings.docs_dirs, uploads_dir])
    return uploads_dir


def list_all_sources(settings: Settings) -> dict[str, Any]:
    """Return mirror folders (Sources.txt), direct DOCS_DIRS, MAILS_DIRS, and manual uploads."""
    sources_txt = get_sources_txt_path(settings)
    mirror_entries = parse_sources_txt(sources_txt)
    uploads_dir = get_manual_uploads_dir(settings)

    direct_dirs: list[dict[str, Any]] = []
    for d in settings.docs_dirs:
        p = Path(d)
        is_mirror_target = p.name.lower() == "bibliotheque"
        is_uploads = os.path.normcase(os.path.abspath(str(p))) == os.path.normcase(os.path.abspath(str(uploads_dir)))
        direct_dirs.append(
            {
                "path": str(p),
                "name": p.name or str(p),
                "exists": p.exists(),
                "is_mirror_target": is_mirror_target,
                "is_uploads": is_uploads,
                "removable": not is_mirror_target and not is_uploads,
            }
        )

    manual_files: list[dict[str, Any]] = []
    upload_subfolders: list[str] = []
    if uploads_dir.exists():
        for child in sorted(uploads_dir.iterdir()):
            if child.is_dir():
                upload_subfolders.append(child.name)
        for root, _, files in os.walk(uploads_dir):
            root_p = Path(root)
            for fname in sorted(files):
                fp = root_p / fname
                if fp.suffix.lower() in ALLOWED_UPLOAD_EXTENSIONS and not fname.startswith("~$"):
                    rel = fp.relative_to(uploads_dir)
                    manual_files.append(
                        {
                            "name": fname,
                            "rel_path": str(rel).replace("\\", "/"),
                            "file_path": str(fp.resolve()),
                            "folder": rel.parts[0] if len(rel.parts) > 1 else "Racine",
                            "size_kb": round(fp.stat().st_size / 1024, 1),
                        }
                    )

    return {
        "rag_base_dir": str(detect_rag_base_dir(settings)),
        "sources_txt_path": str(sources_txt),
        "has_sync_script": get_sync_script_path(settings).exists(),
        "mirror_sources": mirror_entries,
        "direct_dirs": direct_dirs,
        "mails_dirs": [str(d) for d in settings.mails_dirs],
        "uploads_dir": str(uploads_dir),
        "upload_subfolders": upload_subfolders,
        "manual_files": manual_files[:200],
        "manual_files_count": len(manual_files),
        "allowed_extensions": sorted(ALLOWED_UPLOAD_EXTENSIONS),
    }


def add_source_folder(
    settings: Settings,
    folder_path: str,
    mode: str = "direct",
    excludes: list[str] | None = None,
) -> dict[str, Any]:
    """Add a folder either to direct DOCS_DIRS (.env) or to SharePoint mirror Sources.txt."""
    cleaned = folder_path.strip().strip('"').strip("'")
    if not cleaned:
        raise ValueError("Le chemin du dossier est vide.")
    target = Path(cleaned)
    if not target.exists() or not target.is_dir():
        raise ValueError(f"Dossier introuvable : {cleaned}")

    abs_str = str(target.resolve())
    clean_excludes = [e.strip().strip('"').strip("'") for e in (excludes or []) if e.strip()]

    if mode == "mirror":
        sources_txt = get_sources_txt_path(settings)
        entries = parse_sources_txt(sources_txt)
        norm_new = os.path.normcase(abs_str)
        for e in entries:
            if os.path.normcase(os.path.abspath(e["path"])) == norm_new:
                e["enabled"] = True
                if clean_excludes:
                    e["excludes"] = clean_excludes
                save_sources_txt(sources_txt, entries)
                return {"status": "updated", "mode": "mirror", "path": abs_str}
        entries.append({"path": abs_str, "excludes": clean_excludes, "enabled": True})
        save_sources_txt(sources_txt, entries)
        return {"status": "added", "mode": "mirror", "path": abs_str}

    # Direct mode: add directly to DOCS_DIRS in .env
    _update_env_docs_dirs([*settings.docs_dirs, target.resolve()])
    return {"status": "added", "mode": "direct", "path": abs_str}


def toggle_or_remove_source_folder(
    settings: Settings,
    folder_path: str,
    mode: str,
    action: str = "remove",
) -> dict[str, Any]:
    """Remove or toggle enabled state for a folder in Sources.txt or direct DOCS_DIRS."""
    norm_target = os.path.normcase(os.path.abspath(folder_path.strip().strip('"')))

    if mode == "mirror":
        sources_txt = get_sources_txt_path(settings)
        entries = parse_sources_txt(sources_txt)
        updated: list[dict[str, Any]] = []
        found = False
        for e in entries:
            if os.path.normcase(os.path.abspath(e["path"])) == norm_target:
                found = True
                if action == "toggle":
                    e["enabled"] = not bool(e.get("enabled", True))
                    updated.append(e)
                # action == "remove": omit entry
            else:
                updated.append(e)
        if not found:
            raise ValueError("Dossier non trouvé dans Sources.txt.")
        save_sources_txt(sources_txt, updated)
        return {"status": "ok", "action": action, "mode": "mirror"}

    # Direct DOCS_DIRS removal (refuse removing core Bibliotheque or Imports_Manuels)
    uploads_norm = os.path.normcase(os.path.abspath(str(get_manual_uploads_dir(settings))))
    kept: list[Path] = []
    removed = False
    for d in settings.docs_dirs:
        d_norm = os.path.normcase(os.path.abspath(str(d)))
        if d_norm == norm_target:
            if d.name.lower() == "bibliotheque" or d_norm == uploads_norm:
                raise ValueError("Impossible de retirer un dossier système protégé.")
            removed = True
            continue
        kept.append(d)
    if not removed:
        raise ValueError("Dossier non trouvé dans DOCS_DIRS.")
    _update_env_docs_dirs(kept)
    return {"status": "ok", "action": "remove", "mode": "direct"}


def sanitize_subfolder(name: str) -> str:
    cleaned = _SAFE_SUBFOLDER_RE.sub("", (name or "").strip()).strip(" ._-")
    return cleaned[:60]


def save_uploaded_file(
    settings: Settings,
    filename: str,
    content: bytes,
    project_folder: str = "",
) -> dict[str, Any]:
    """Save an uploaded document safely into Imports_Manuels/<project_folder>/."""
    safe_name = Path(filename or "document").name
    ext = Path(safe_name).suffix.lower()
    if ext not in ALLOWED_UPLOAD_EXTENSIONS:
        raise ValueError(
            f"Format non supporté ({ext}). Formats acceptés : {', '.join(sorted(ALLOWED_UPLOAD_EXTENSIONS))}"
        )
    if not content:
        raise ValueError(f"Le fichier '{safe_name}' est vide.")

    uploads_root = ensure_manual_uploads_registered(settings)
    sub = sanitize_subfolder(project_folder)
    dest_dir = (uploads_root / sub) if sub else uploads_root
    dest_dir.mkdir(parents=True, exist_ok=True)

    dest_path = dest_dir / safe_name
    # Avoid silent overwrite collision only if different content; overwrite if same name
    dest_path.write_bytes(content)
    return {
        "file_name": safe_name,
        "file_path": str(dest_path.resolve()),
        "folder": sub or "Racine",
        "size_kb": round(len(content) / 1024, 1),
    }


def delete_manual_file(settings: Settings, file_path: str) -> dict[str, Any]:
    """Delete a file ONLY if it lives inside Imports_Manuels/."""
    uploads_root = get_manual_uploads_dir(settings).resolve()
    target = Path(file_path).resolve()
    try:
        target.relative_to(uploads_root)
    except ValueError as exc:
        raise ValueError("Suppression autorisée uniquement dans Imports_Manuels/.") from exc
    if not target.exists() or not target.is_file():
        raise ValueError("Fichier introuvable.")
    target.unlink()
    return {"status": "deleted", "file_path": str(target)}


def pick_folder_native() -> str | None:
    """Open a modern native OS folder picker (topmost, Explorer/IFileOpenDialog on Windows)."""
    import base64

    # 1. Preferred: native tkinter.filedialog.askdirectory in an isolated subprocess
    #    (uses modern Windows IFileOpenDialog with Quick Access/OneDrive and stays strictly topmost)
    tk_code = (
        "import sys, tkinter as tk\n"
        "from tkinter import filedialog\n"
        "root = tk.Tk()\n"
        "root.withdraw()\n"
        "try:\n"
        "    root.wm_attributes('-topmost', True)\n"
        "    root.lift()\n"
        "    root.focus_force()\n"
        "except Exception:\n"
        "    pass\n"
        "chosen = filedialog.askdirectory(\n"
        "    parent=root,\n"
        "    title='Sélectionner un dossier à ajouter au RAG local',\n"
        "    mustexist=True,\n"
        ")\n"
        "root.destroy()\n"
        "if chosen:\n"
        "    sys.stdout.buffer.write(chosen.encode('utf-8'))\n"
    )
    py_exe = sys.executable
    # Under pythonw.exe, prefer sibling python.exe so stdout pipe is reliably captured
    if sys.platform == "win32" and Path(py_exe).name.lower() == "pythonw.exe":
        sibling = Path(py_exe).with_name("python.exe")
        if sibling.exists():
            py_exe = str(sibling)

    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        proc = subprocess.run(
            [py_exe, "-c", tk_code],
            capture_output=True,
            creationflags=flags,
            timeout=180,
        )
        if proc.returncode == 0:
            chosen = proc.stdout.decode("utf-8", errors="replace").strip()
            if chosen:
                return str(Path(chosen))
            return None
    except Exception:
        pass

    # 2. Windows PowerShell fallback (-EncodedCommand UTF-16LE avoids any quoting/accent bug)
    if sys.platform != "win32":
        return None
    ps_script = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8\n"
        "Add-Type -AssemblyName System.Windows.Forms\n"
        "$dlg = New-Object System.Windows.Forms.FolderBrowserDialog\n"
        "$dlg.Description = 'Selectionner un dossier a ajouter au RAG local'\n"
        "$dlg.ShowNewFolderButton = $false\n"
        "$owner = New-Object System.Windows.Forms.Form\n"
        "$owner.TopMost = $true\n"
        "$owner.StartPosition = 'CenterScreen'\n"
        "$owner.Opacity = 0\n"
        "$owner.ShowInTaskbar = $false\n"
        "$owner.Show()\n"
        "$owner.Activate()\n"
        "$res = $dlg.ShowDialog($owner)\n"
        "$owner.Close()\n"
        "if ($res -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $dlg.SelectedPath }\n"
    )
    enc = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-STA", "-EncodedCommand", enc],
        capture_output=True,
        creationflags=flags,
        timeout=180,
    )
    chosen = proc.stdout.decode("utf-8", errors="replace").strip()
    return chosen or None
