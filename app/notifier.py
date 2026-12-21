from typing import Any, Dict, Optional, Tuple

import httpx

from app.database import add_log

EVENT_SETTING_MAP = {
    "new_chapters": "notify_on_new_chapters",
    "stubbed": "notify_on_stubbed",
    "error": "notify_on_error",
}

EVENT_COLORS = {
    "new_chapters": 0x22C55E,  # green
    "stubbed": 0xF59E0B,       # amber
    "error": 0xEF4444,         # red
    "test": 0x6366F1,          # indigo
}


async def _dispatch_webhook(
    notify_type: str,
    url: str,
    token: str,
    user_key: str,
    event: str,
    title: str,
    message: str,
    book: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, str]:
    notify_type = (notify_type or "discord").strip().lower()
    url = (url or "").strip()
    token = (token or "").strip()
    user_key = (user_key or "").strip()

    async with httpx.AsyncClient(timeout=15.0) as client:
        if notify_type == "discord":
            if not url:
                return False, "Discord Webhook URL is required."
            embed: Dict[str, Any] = {
                "title": title,
                "description": message,
                "color": EVENT_COLORS.get(event, 0x6366F1),
            }
            if book and book.get("source_url"):
                embed["url"] = book["source_url"]
            resp = await client.post(
                url,
                json={"username": "NovelOrbit", "embeds": [embed]},
            )

        elif notify_type == "ntfy":
            if not url:
                return False, "ntfy topic URL is required (e.g. https://ntfy.sh/my-novelorbit)."
            headers = {
                "Title": title,
                "Tags": "books" if event != "error" else "warning",
            }
            if token:
                headers["Authorization"] = f"Bearer {token}"
            resp = await client.post(url, content=message.encode("utf-8"), headers=headers)

        elif notify_type == "gotify":
            if not url:
                return False, "Gotify server URL is required (e.g. https://gotify.example.com)."
            if not token:
                return False, "Gotify App Token is required."
            endpoint = url.rstrip("/")
            if not endpoint.endswith("/message"):
                endpoint = f"{endpoint}/message"
            resp = await client.post(
                endpoint,
                params={"token": token},
                json={"title": title, "message": message, "priority": 7 if event == "error" else 5},
            )

        elif notify_type == "pushover":
            if not token or not user_key:
                return False, "Pushover requires both App API Token and User Key."
            endpoint = url or "https://api.pushover.net/1/messages.json"
            resp = await client.post(
                endpoint,
                data={
                    "token": token,
                    "user": user_key,
                    "title": title,
                    "message": message,
                    "priority": 1 if event == "error" else 0,
                },
            )

        else:
            # Generic JSON webhook
            if not url:
                return False, "Webhook URL is required."
            headers = {"Content-Type": "application/json"}
            if token:
                headers["Authorization"] = f"Bearer {token}"
            payload: Dict[str, Any] = {
                "source": "NovelOrbit",
                "event": event,
                "title": title,
                "message": message,
            }
            if book:
                payload["book"] = {
                    "id": book.get("id"),
                    "title": book.get("title"),
                    "author": book.get("author"),
                    "source_url": book.get("source_url"),
                }
            resp = await client.post(url, json=payload, headers=headers)

    if resp.status_code >= 400:
        return False, f"Webhook returned HTTP {resp.status_code}: {resp.text[:200]}"
    return True, f"Sent via {notify_type} (HTTP {resp.status_code})"


async def send_notification(
    settings: Dict[str, str],
    event: str,
    title: str,
    message: str,
    book: Optional[Dict[str, Any]] = None,
    db_path=None,
) -> bool:
    """Fire a notification if enabled for this event. Never raises."""
    if str(settings.get("notify_enabled", "false")).lower() != "true":
        return False
    event_key = EVENT_SETTING_MAP.get(event)
    if event_key and str(settings.get(event_key, "true")).lower() != "true":
        return False

    try:
        ok, detail = await _dispatch_webhook(
            notify_type=settings.get("notify_type", "discord"),
            url=settings.get("notify_url", ""),
            token=settings.get("notify_token", ""),
            user_key=settings.get("notify_user_key", ""),
            event=event,
            title=title,
            message=message,
            book=book,
        )
        if not ok:
            add_log(
                f"Notification failed ({event}): {detail}",
                level="warning",
                book_id=book.get("id") if book else None,
                db_path=db_path,
            )
        return ok
    except Exception as exc:
        add_log(
            f"Notification error ({event}): {exc}",
            level="warning",
            book_id=book.get("id") if book else None,
            db_path=db_path,
        )
        return False


async def send_test_notification(settings: Dict[str, str]) -> Tuple[bool, str]:
    try:
        return await _dispatch_webhook(
            notify_type=settings.get("notify_type", "discord"),
            url=settings.get("notify_url", ""),
            token=settings.get("notify_token", ""),
            user_key=settings.get("notify_user_key", ""),
            event="test",
            title="NovelOrbit Test Notification",
            message="Notifications are configured and working! You will receive alerts for new chapters, stubbed chapters, and sync errors.",
        )
    except Exception as exc:
        return False, str(exc)
