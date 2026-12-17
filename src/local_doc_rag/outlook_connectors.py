"""Connecteurs Outlook Classique (Windows COM/MAPI) : Calendrier (lecture seule) & Brouillons (HITL).

Securite :
- Calendrier : strictement en lecture seule.
- Brouillons : appelle UNIQUEMENT .Save() (et optionnellement .Display()), JAMAIS .Send().
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)

OL_FOLDER_CALENDAR = 9
OL_MAIL_ITEM = 0
OL_APPOINTMENT_CLASS = 26


def _format_dt(val: Any) -> str:
    if val is None:
        return ""
    try:
        return val.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return str(val)


def list_upcoming_meetings(
    days_ahead: int = 7,
    days_back: int = 0,
    max_items: int = 40,
) -> dict[str, Any]:
    """Lit les reunions du calendrier Outlook sur la fenetre [-days_back, +days_ahead]."""
    try:
        import pythoncom
        import win32com.client
    except ImportError as exc:
        raise RuntimeError("pywin32 est requis pour lire le calendrier Outlook sous Windows.") from exc

    days_ahead = max(1, min(int(days_ahead), 90))
    days_back = max(0, min(int(days_back), 30))
    max_items = max(1, min(int(max_items), 150))

    now = datetime.now()
    start_dt = (now - timedelta(days=days_back)).replace(hour=0, minute=0, second=0, microsecond=0)
    end_dt = (now + timedelta(days=days_ahead)).replace(hour=23, minute=59, second=59, microsecond=0)

    pythoncom.CoInitialize()
    try:
        outlook = win32com.client.Dispatch("Outlook.Application")
        namespace = outlook.GetNamespace("MAPI")
        cal_folder = namespace.GetDefaultFolder(OL_FOLDER_CALENDAR)
        items = cal_folder.Items
        items.Sort("[Start]")
        items.IncludeRecurrences = True

        # Format filtre Outlook MAPI independant de la locale via MM/DD/YYYY HH:MM
        start_filter = start_dt.strftime("%m/%d/%Y %I:%M %p")
        end_filter = end_dt.strftime("%m/%d/%Y %I:%M %p")
        restriction = f"[Start] >= '{start_filter}' AND [Start] <= '{end_filter}'"
        try:
            restricted = items.Restrict(restriction)
        except Exception:
            # Fallback FR format DD/MM/YYYY HH:MM si locale Outlook stricte
            start_fr = start_dt.strftime("%d/%m/%Y %H:%M")
            end_fr = end_dt.strftime("%d/%m/%Y %H:%M")
            restricted = items.Restrict(f"[Start] >= '{start_fr}' AND [Start] <= '{end_fr}'")

        meetings: list[dict[str, Any]] = []
        for appt in restricted:
            try:
                if getattr(appt, "Class", None) != OL_APPOINTMENT_CLASS:
                    continue
                s_val = getattr(appt, "Start", None)
                e_val = getattr(appt, "End", None)
                # Verification Python explicite sur la fenetre
                if s_val is not None:
                    s_naive = datetime(s_val.year, s_val.month, s_val.day, s_val.hour, s_val.minute)
                    if s_naive < start_dt or s_naive > end_dt:
                        continue
                subject = str(getattr(appt, "Subject", "") or "(Sans titre)").strip()
                location = str(getattr(appt, "Location", "") or "").strip()
                organizer = str(getattr(appt, "Organizer", "") or "").strip()
                req_att = str(getattr(appt, "RequiredAttendees", "") or "").strip()
                opt_att = str(getattr(appt, "OptionalAttendees", "") or "").strip()
                body = str(getattr(appt, "Body", "") or "").strip()
                is_all_day = bool(getattr(appt, "AllDayEvent", False))
                is_recurring = bool(getattr(appt, "IsRecurring", False))
                meetings.append(
                    {
                        "subject": subject,
                        "start": _format_dt(s_val),
                        "end": _format_dt(e_val),
                        "all_day": is_all_day,
                        "recurring": is_recurring,
                        "location": location,
                        "organizer": organizer,
                        "required_attendees": req_att,
                        "optional_attendees": opt_att,
                        "body_preview": body[:600],
                    }
                )
                if len(meetings) >= max_items:
                    break
            except Exception as exc:
                logger.debug("Evenement calendrier ignore : %s", exc)
                continue

        meetings.sort(key=lambda m: m.get("start", ""))
        return {
            "window_start": start_dt.strftime("%Y-%m-%d"),
            "window_end": end_dt.strftime("%Y-%m-%d"),
            "count": len(meetings),
            "meetings": meetings,
        }
    finally:
        pythoncom.CoUninitialize()


def create_outlook_draft(
    to: str,
    subject: str,
    body: str,
    *,
    cc: str = "",
    reply_to_entry_id: str | None = None,
    reply_all: bool = False,
    open_window: bool = False,
) -> dict[str, Any]:
    """Cree un BROUILLON Outlook Classique (HITL : sauvegarde uniquement, JAMAIS d'envoi auto).

    Args:
        to: Destinataire(s) separes par ';'. (Optionnel si reply_to_entry_id est fourni.)
        subject: Objet du mail (conserve le sujet 'RE:' d'origine si reply_to_entry_id et subject vide).
        body: Corps texte du brouillon.
        cc: Copie optionnelle.
        reply_to_entry_id: EntryID Outlook d'un mail existant pour creer un brouillon de reponse.
        reply_all: Si True avec reply_to_entry_id, utilise ReplyAll().
        open_window: Si True, ouvre la fenetre de brouillon dans Outlook pour relecture/envoi manuel.
    """
    try:
        import pythoncom
        import win32com.client
    except ImportError as exc:
        raise RuntimeError("pywin32 est requis pour creer un brouillon Outlook sous Windows.") from exc

    to_clean = (to or "").strip()
    subject_clean = (subject or "").strip()
    body_clean = (body or "").strip()
    cc_clean = (cc or "").strip()

    if not body_clean:
        raise ValueError("Le corps du brouillon ne peut pas etre vide.")
    if not reply_to_entry_id and not to_clean:
        raise ValueError("Precisez au moins un destinataire (`to`) ou un `reply_to_entry_id`.")

    pythoncom.CoInitialize()
    try:
        outlook = win32com.client.Dispatch("Outlook.Application")
        namespace = outlook.GetNamespace("MAPI")

        mode = "new_draft"
        mail: Any = None
        if reply_to_entry_id:
            try:
                orig = namespace.GetItemFromID(reply_to_entry_id)
                mail = orig.ReplyAll() if reply_all else orig.Reply()
                mode = "reply_all_draft" if reply_all else "reply_draft"
                if to_clean:
                    mail.To = to_clean
                if cc_clean:
                    existing_cc = str(getattr(mail, "CC", "") or "").strip()
                    mail.CC = f"{existing_cc}; {cc_clean}".strip("; ") if existing_cc else cc_clean
                if subject_clean:
                    mail.Subject = subject_clean
                existing_body = str(getattr(mail, "Body", "") or "")
                mail.Body = f"{body_clean}\n\n{existing_body}"
            except Exception as exc:
                logger.warning("Impossible de lier reply_to_entry_id (%s), fallback nouveau brouillon.", exc)
                mail = None

        if mail is None:
            mail = outlook.CreateItem(OL_MAIL_ITEM)
            mail.To = to_clean
            if cc_clean:
                mail.CC = cc_clean
            mail.Subject = subject_clean or "(Sans objet)"
            mail.Body = body_clean

        # STRICTEMENT .Save() : l'utilisateur relit et envoie lui-meme dans Outlook
        mail.Save()
        draft_entry_id = str(getattr(mail, "EntryID", "") or "")
        final_to = str(getattr(mail, "To", "") or "")
        final_cc = str(getattr(mail, "CC", "") or "")
        final_subject = str(getattr(mail, "Subject", "") or "")

        if open_window:
            try:
                mail.Display(False)
            except Exception as exc:
                logger.warning("Impossible d'afficher la fenetre brouillon : %s", exc)

        return {
            "status": "draft_saved",
            "sent": False,
            "mode": mode,
            "entry_id": draft_entry_id,
            "to": final_to,
            "cc": final_cc,
            "subject": final_subject,
            "opened_in_outlook": bool(open_window),
            "note": "Brouillon enregistre dans Outlook (jamais envoye automatiquement).",
        }
    finally:
        pythoncom.CoUninitialize()
