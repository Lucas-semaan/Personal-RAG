"""Synchronisation locale (lecture seule) d'Outlook Classique (COM/MAPI) vers MAILS_DIRS.

Exporte les mails de toutes les boites configurees dans Outlook (sauf corbeille,
spam et dossiers techniques) en fichiers .json compatibles avec local-doc-rag,
de maniere incrementale (suivi par EntryID), et purge automatiquement les mails
supprimes (envoyes a la corbeille/spam ou deplaces) de l'export local.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import tempfile
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Settings, load_settings
from .parsers import DOC_EXTENSIONS, parse_file

logger = logging.getLogger(__name__)

# Extensions de pieces jointes dont le texte est extrait automatiquement lors de la synchro Outlook
EXTRACTABLE_ATT_EXTENSIONS: set[str] = set(DOC_EXTENSIONS) | {".txt", ".md"}
MAX_ATT_SIZE_BYTES = 12 * 1024 * 1024
MAX_CHARS_PER_ATT = 6000
MAX_TOTAL_ATT_CHARS = 15000

# Dossiers exclus par defaut (corbeille, spam et dossiers systeme Outlook non-mails)
DEFAULT_EXCLUDED_FOLDERS: set[str] = {
    "elements supprimes",
    "deleted items",
    "corbeille",
    "trash",
    "bin",
    "courrier indesirable",
    "junk email",
    "junk e-mail",
    "junk",
    "spam",
    "boite d'envoi",
    "outbox",
    "problemes de synchronisation",
    "sync issues",
    "conflits",
    "conflicts",
    "echecs locaux",
    "local failures",
    "echecs du serveur",
    "server failures",
    "conversation action settings",
    "parametres des etapes rapides",
    "quick step settings",
    "flux rss",
    "rss feeds",
    "social activity notifications",
    "racine de yammer",
    "yammer root",
    "files",
    "fichiers",
    "historique des conversations",
    "conversation history",
    "externalcontacts",
}

OL_MAIL_ITEM_TYPE = 0   # Folder.DefaultItemType == olMailItem
OL_MAIL_CLASS = 43      # MailItem.Class == olMail

# Garde-fou : si une boite avait >= ce nombre de mails suivis mais renvoie 0 mail lors d'un scan
# (ex. profil Outlook hors-ligne / en cours de chargement), on saute la purge pour cette boite.
_EMPTY_SCAN_GUARD_MIN_TRACKED = 20


def _normalize_name(name: str) -> str:
    nfkd = unicodedata.normalize("NFKD", name or "")
    ascii_str = "".join(c for c in nfkd if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", ascii_str).strip().lower()


def _safe_slug(text: str, max_len: int = 48) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    ascii_str = "".join(c for c in nfkd if not unicodedata.combining(c))
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", ascii_str).strip("._-")
    return (cleaned[:max_len] or "mail").strip("._-")


def _is_inside_dir(path: Path, root: Path) -> bool:
    """Return True if path resolves strictly inside root (case-insensitive on Windows)."""
    try:
        p_norm = os.path.normcase(os.path.abspath(str(path)))
        r_norm = os.path.normcase(os.path.abspath(str(root)))
        return os.path.commonpath([p_norm, r_norm]) == r_norm and p_norm != r_norm
    except ValueError:
        return False


def _cleanup_empty_dirs(root: Path) -> None:
    """Remove empty subdirectories strictly below root without deleting root itself."""
    if not root.exists():
        return
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        cur = Path(dirpath)
        if cur == root:
            continue
        if not dirnames and not filenames:
            try:
                cur.rmdir()
            except OSError:
                pass


def _extract_sender(item: Any) -> str:
    name = ""
    addr = ""
    try:
        name = str(getattr(item, "SenderName", "") or "").strip()
    except Exception:
        pass
    try:
        addr_type = str(getattr(item, "SenderEmailType", "") or "").upper()
        raw_addr = str(getattr(item, "SenderEmailAddress", "") or "").strip()
        if addr_type == "EX":
            try:
                ex_user = item.Sender.GetExchangeUser()
                if ex_user and ex_user.PrimarySmtpAddress:
                    addr = str(ex_user.PrimarySmtpAddress).strip()
            except Exception:
                addr = raw_addr
        else:
            addr = raw_addr
    except Exception:
        pass

    if name and addr and name.lower() != addr.lower():
        return f"{name} <{addr}>"
    return addr or name


def _format_received_time(item: Any) -> tuple[str, str]:
    """Retourne (iso_str, date_prefix_YYYY-MM-DD)."""
    dt = None
    for attr in ("ReceivedTime", "SentOn", "CreationTime"):
        try:
            val = getattr(item, attr, None)
            if val is not None:
                dt = val
                break
        except Exception:
            continue
    if dt is None:
        return "", "0000-00-00"
    try:
        # pywintypes.datetime est compatible datetime
        iso = dt.strftime("%Y-%m-%d %H:%M:%S")
        prefix = dt.strftime("%Y-%m-%d")
        return iso, prefix
    except Exception:
        s = str(dt)
        return s, s[:10] if len(s) >= 10 else "0000-00-00"


def _load_state(state_path: Path) -> dict[str, str]:
    if not state_path.exists():
        return {}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("exported_ids"), dict):
            return data["exported_ids"]
    except Exception:
        pass
    return {}


def _save_state(state_path: Path, exported_ids: dict[str, str], summary: dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "last_sync": datetime.now(timezone.utc).isoformat(),
        "total_exported": len(exported_ids),
        "last_summary": summary,
        "exported_ids": exported_ids,
    }
    state_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _walk_mail_folders(
    folder: Any,
    excluded: set[str],
    rel_parts: list[str],
) -> tuple[list[tuple[Any, list[str]]], int]:
    """Walk non-excluded mail folders recursively, returning (folders, walk_error_count)."""
    results: list[tuple[Any, list[str]]] = []
    walk_errors = 0
    try:
        subfolders = list(folder.Folders)
    except Exception as exc:
        logger.warning("Sous-dossiers Outlook inaccessibles (%s): %s", "/".join(rel_parts) or "root", exc)
        return results, 1

    for sub in subfolders:
        try:
            name = str(sub.Name or "")
            norm = _normalize_name(name)
            if norm in excluded:
                continue
            item_type = getattr(sub, "DefaultItemType", -1)
            if item_type != OL_MAIL_ITEM_TYPE:
                continue
            cur_parts = rel_parts + [name]
            results.append((sub, cur_parts))
            sub_results, sub_errors = _walk_mail_folders(sub, excluded, cur_parts)
            results.extend(sub_results)
            walk_errors += sub_errors
        except Exception as exc:
            walk_errors += 1
            logger.warning("Dossier Outlook ignore (%s): %s", getattr(sub, "Name", "?"), exc)
    return results, walk_errors


def _prune_deleted_for_mailbox(
    *,
    base_out: Path,
    mb_slug: str,
    exported_ids: dict[str, str],
    seen_entry_ids: set[str],
    remove_untracked_orphans: bool = False,
) -> int:
    """Remove locally exported .json files for mails no longer present in active Outlook folders.

    Handles mails moved to Trash/Corbeille, Spam/Junk, permanently deleted, or moved to another
    folder (which creates a new MAPI EntryID in Exchange).
    """
    mb_dir = base_out / mb_slug
    tracked_for_mb = [
        (eid, fpath_str)
        for eid, fpath_str in list(exported_ids.items())
        if _is_inside_dir(Path(fpath_str), mb_dir)
    ]

    if len(tracked_for_mb) >= _EMPTY_SCAN_GUARD_MIN_TRACKED and not seen_entry_ids:
        logger.warning(
            "Purge ignoree pour %s : 0 mail vu alors que %d etaient suivis (profil Outlook hors-ligne ?).",
            mb_slug,
            len(tracked_for_mb),
        )
        return 0

    pruned = 0
    for eid, fpath_str in tracked_for_mb:
        if eid in seen_entry_ids:
            continue
        fp = Path(fpath_str)
        if fp.exists() and fp.suffix.lower() == ".json" and _is_inside_dir(fp, base_out):
            try:
                fp.unlink()
            except OSError as exc:
                logger.warning("Impossible de supprimer le mail purge %s: %s", fp, exc)
                continue
        exported_ids.pop(eid, None)
        pruned += 1

    if remove_untracked_orphans and mb_dir.exists():
        active_paths = {
            os.path.normcase(os.path.abspath(p))
            for p in exported_ids.values()
            if _is_inside_dir(Path(p), mb_dir)
        }
        for dirpath, _, filenames in os.walk(mb_dir):
            for fname in filenames:
                if not fname.lower().endswith(".json"):
                    continue
                fp = Path(dirpath) / fname
                if os.path.normcase(os.path.abspath(str(fp))) not in active_paths:
                    try:
                        fp.unlink()
                        pruned += 1
                    except OSError as exc:
                        logger.warning("Impossible de supprimer l'orphelin %s: %s", fp, exc)

    _cleanup_empty_dirs(mb_dir)
    return pruned


def _extract_attachment_texts(item: Any, *, extract_content: bool) -> tuple[list[str], list[dict[str, Any]]]:
    """List attachment filenames and optionally extract searchable text from supported docs."""
    names: list[str] = []
    extracted: list[dict[str, Any]] = []
    try:
        att_col = item.Attachments
        att_count = att_col.Count
    except Exception:
        return names, extracted

    if att_count == 0:
        return names, extracted

    total_chars = 0
    tmp_ctx = tempfile.TemporaryDirectory(prefix="rag_outlook_att_") if extract_content else None
    try:
        tmp_dir = Path(tmp_ctx.name) if tmp_ctx is not None else None
        for a_idx in range(1, att_count + 1):
            try:
                att = att_col.Item(a_idx)
                att_name = str(getattr(att, "FileName", "") or "").strip()
                if not att_name:
                    continue
                names.append(att_name)

                if not extract_content or tmp_dir is None or total_chars >= MAX_TOTAL_ATT_CHARS:
                    continue
                ext = Path(att_name).suffix.lower()
                if ext not in EXTRACTABLE_ATT_EXTENSIONS:
                    continue
                att_size = int(getattr(att, "Size", 0) or 0)
                if att_size <= 0 or att_size > MAX_ATT_SIZE_BYTES:
                    continue

                safe_att_name = f"{a_idx}_{_safe_slug(Path(att_name).stem, max_len=40)}{ext}"
                tmp_path = tmp_dir / safe_att_name
                att.SaveAsFile(str(tmp_path))

                if ext in {".txt", ".md"}:
                    text = tmp_path.read_text(encoding="utf-8", errors="replace").strip()
                else:
                    units = parse_file(tmp_path, force_mail=False)
                    text = "\n\n".join(u.text for u in units if u.text).strip()
                if not text:
                    continue

                budget = min(MAX_CHARS_PER_ATT, MAX_TOTAL_ATT_CHARS - total_chars)
                snippet = text[:budget].strip()
                if snippet:
                    total_chars += len(snippet)
                    extracted.append({"file_name": att_name, "chars": len(snippet), "text": snippet})
            except Exception as exc:
                logger.debug("Extraction PJ Outlook ignoree (%d): %s", a_idx, exc)
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()

    return names, extracted


def sync_outlook_to_dir(
    settings: Settings | None = None,
    target_dir: Path | None = None,
    include_mailboxes: list[str] | None = None,
    exclude_folders: list[str] | None = None,
    since_date: str | None = None,
    force: bool = False,
    prune_deleted: bool = True,
    extract_attachments: bool | None = None,
) -> dict[str, Any]:
    """Exporte en lecture seule les mails d'Outlook Classique vers MAILS_DIRS/outlook/.

    Args:
        settings: Configuration local-doc-rag (defaut: load_settings()).
        target_dir: Dossier cible racine (defaut: settings.mails_dirs[0] / 'outlook').
        include_mailboxes: Filtre optionnel sur les noms de boites (defaut: toutes les boites).
        exclude_folders: Noms de dossiers supplementaires a exclure (en plus de la corbeille/spam/systeme).
        since_date: Date minimale YYYY-MM-DD optionnelle (None = tout l'historique).
        force: Si True, re-exporte meme les EntryID deja enregistres.
        prune_deleted: Si True (defaut), supprime les exports locaux des mails envoyes a la
            corbeille, au spam ou supprimes depuis la derniere synchro (pour chaque boite scannee sans erreur).
    """
    try:
        import pythoncom
        import win32com.client
    except ImportError as exc:
        raise RuntimeError(
            "pywin32 est requis pour lire Outlook Classique sous Windows."
        ) from exc

    cfg = settings or load_settings()
    do_extract_att = cfg.outlook_extract_attachments if extract_attachments is None else bool(extract_attachments)
    if target_dir is None:
        if not cfg.mails_dirs:
            raise ValueError("Aucun MAILS_DIRS configure dans .env.")
        base_out = cfg.mails_dirs[0] / "outlook"
    else:
        base_out = Path(target_dir).expanduser()
    base_out.mkdir(parents=True, exist_ok=True)

    state_path = cfg.qdrant_path.parent / "outlook_sync_state.json"
    previous_state = _load_state(state_path)
    exported_ids = {} if force else dict(previous_state)

    excluded = set(DEFAULT_EXCLUDED_FOLDERS)
    if exclude_folders:
        excluded.update(_normalize_name(x) for x in exclude_folders)

    include_set = {_normalize_name(m) for m in include_mailboxes} if include_mailboxes else None

    pythoncom.CoInitialize()
    try:
        outlook = win32com.client.Dispatch("Outlook.Application")
        namespace = outlook.GetNamespace("MAPI")

        stats_by_mailbox: dict[str, dict[str, int]] = {}
        folders_scanned = 0
        total_seen = 0
        total_exported = 0
        total_skipped_existing = 0
        total_skipped_non_mail = 0
        total_pruned = 0
        total_errors = 0

        for store in namespace.Stores:
            mailbox_name = str(getattr(store, "DisplayName", "") or "Mailbox").strip()
            if include_set and _normalize_name(mailbox_name) not in include_set:
                continue
            try:
                root = store.GetRootFolder()
            except Exception as exc:
                logger.warning("Boite inaccessible (%s): %s", mailbox_name, exc)
                continue

            mb_slug = _safe_slug(mailbox_name, max_len=40)
            mb_stats = {
                "folders": 0,
                "exported": 0,
                "skipped_existing": 0,
                "pruned_deleted": 0,
                "errors": 0,
            }
            mail_folders, walk_errors = _walk_mail_folders(root, excluded, [])
            mb_seen_ids: set[str] = set()
            mb_unreadable_folders = walk_errors
            mb_id_read_errors = 0

            for folder, rel_parts in mail_folders:
                folders_scanned += 1
                mb_stats["folders"] += 1
                folder_label = "/".join(rel_parts)
                # Sous-dossier local court et propre
                rel_slugs = [_safe_slug(p, max_len=28) for p in rel_parts]
                out_folder = base_out.joinpath(mb_slug, *rel_slugs)

                try:
                    items = folder.Items
                    count = items.Count
                except Exception as exc:
                    mb_unreadable_folders += 1
                    logger.warning("Lecture impossible %s/%s: %s", mailbox_name, folder_label, exc)
                    continue
                if count == 0:
                    continue

                out_folder.mkdir(parents=True, exist_ok=True)
                for idx in range(1, count + 1):
                    try:
                        item = items.Item(idx)
                        if getattr(item, "Class", None) != OL_MAIL_CLASS:
                            total_skipped_non_mail += 1
                            continue
                        total_seen += 1
                        entry_id = str(getattr(item, "EntryID", "") or "")
                        if not entry_id:
                            continue
                        mb_seen_ids.add(entry_id)
                    except Exception as exc:
                        mb_id_read_errors += 1
                        total_errors += 1
                        mb_stats["errors"] += 1
                        logger.debug("Erreur lecture EntryID %d dans %s/%s: %s", idx, mailbox_name, folder_label, exc)
                        continue

                    try:
                        if entry_id in exported_ids and Path(exported_ids[entry_id]).exists():
                            total_skipped_existing += 1
                            mb_stats["skipped_existing"] += 1
                            continue

                        iso_date, date_prefix = _format_received_time(item)
                        if since_date and date_prefix != "0000-00-00" and date_prefix < since_date:
                            continue

                        subject = str(getattr(item, "Subject", "") or "(Sans sujet)").strip()
                        sender = _extract_sender(item)
                        to_str = str(getattr(item, "To", "") or "").strip()
                        cc_str = str(getattr(item, "CC", "") or "").strip()
                        body = str(getattr(item, "Body", "") or "").strip()

                        attachments, att_extracted = _extract_attachment_texts(
                            item, extract_content=do_extract_att
                        )

                        # Ajouter la mention et le contenu extrait des pieces jointes dans le corps pour le RAG
                        full_body = body
                        if attachments:
                            att_header = f"[Pièces jointes : {', '.join(attachments)}]"
                            full_body = f"{body}\n\n{att_header}" if body else att_header
                        if att_extracted:
                            blocks = [
                                f"--- Contenu pièce jointe : {a['file_name']} ---\n{a['text']}"
                                for a in att_extracted
                            ]
                            full_body = f"{full_body}\n\n" + "\n\n".join(blocks)

                        id_hash = hashlib.sha1(entry_id.encode("utf-8")).hexdigest()[:10]
                        subj_slug = _safe_slug(subject, max_len=42)
                        fname = f"{date_prefix}_{id_hash}_{subj_slug}.json"
                        fpath = out_folder / fname

                        payload = {
                            "entry_id": entry_id,
                            "mailbox": mailbox_name,
                            "folder": folder_label,
                            "subject": subject,
                            "from": sender,
                            "to": to_str,
                            "cc": cc_str,
                            "receivedDateTime": iso_date,
                            "attachments": attachments,
                            "attachments_extracted": [a["file_name"] for a in att_extracted],
                            "body": full_body,
                        }
                        fpath.write_text(
                            json.dumps(payload, ensure_ascii=False, indent=2),
                            encoding="utf-8",
                        )
                        exported_ids[entry_id] = str(fpath.resolve())
                        total_exported += 1
                        mb_stats["exported"] += 1
                    except Exception as exc:
                        total_errors += 1
                        mb_stats["errors"] += 1
                        logger.debug("Erreur item %d dans %s/%s: %s", idx, mailbox_name, folder_label, exc)

            if prune_deleted and mb_unreadable_folders == 0 and mb_id_read_errors == 0:
                pruned_mb = _prune_deleted_for_mailbox(
                    base_out=base_out,
                    mb_slug=mb_slug,
                    exported_ids=exported_ids,
                    seen_entry_ids=mb_seen_ids,
                    remove_untracked_orphans=(since_date is None),
                )
                mb_stats["pruned_deleted"] = pruned_mb
                total_pruned += pruned_mb
            elif prune_deleted:
                logger.warning(
                    "Purge sautee pour %s (%d dossier(s) illisible(s), %d erreur(s) lecture EntryID).",
                    mailbox_name,
                    mb_unreadable_folders,
                    mb_id_read_errors,
                )

            stats_by_mailbox[mailbox_name] = mb_stats

        summary = {
            "output_dir": str(base_out.resolve()),
            "mailboxes": stats_by_mailbox,
            "folders_scanned": folders_scanned,
            "total_mails_seen": total_seen,
            "exported_new": total_exported,
            "skipped_existing": total_skipped_existing,
            "pruned_deleted": total_pruned,
            "skipped_non_mail": total_skipped_non_mail,
            "errors": total_errors,
            "total_tracked": len(exported_ids),
        }
        _save_state(state_path, exported_ids, summary)
        return summary
    finally:
        pythoncom.CoUninitialize()


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Exporte les mails Outlook Classique (lecture seule, toutes boites sauf corbeille) "
            "vers MAILS_DIRS et purge les mails supprimes."
        )
    )
    parser.add_argument("--since", type=str, default=None, help="Date minimale YYYY-MM-DD (defaut: tout l'historique)")
    parser.add_argument("--force", action="store_true", help="Re-exporter meme les mails deja presents")
    parser.add_argument(
        "--no-prune",
        action="store_true",
        help="Desactiver la suppression locale des mails envoyes a la corbeille ou supprimes dans Outlook",
    )
    parser.add_argument("--reindex", action="store_true", help="Lancer sync_index Qdrant juste apres l'export")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    settings = load_settings()
    res = sync_outlook_to_dir(
        settings=settings,
        since_date=args.since,
        force=args.force,
        prune_deleted=not args.no_prune,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))

    if args.reindex:
        from .store import LocalDocStore
        idx_res = LocalDocStore(settings).sync(force=False)
        print(json.dumps({"index_sync": idx_res}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
