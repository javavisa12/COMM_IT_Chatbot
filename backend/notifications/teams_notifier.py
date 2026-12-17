"""Post messages to a Microsoft Teams channel through an incoming webhook.

Set TEAMS_WEBHOOK_URL in .env. Create the webhook with the Teams "Workflows"
app ("Post to a channel when a webhook request is received"); the older
Office 365 "Incoming Webhook" connector URLs also work. Both accept the
Adaptive Card payload that send_teams_card() posts.
"""

import os

import requests


class TeamsConfigurationError(RuntimeError):
    """Raised when TEAMS_WEBHOOK_URL is not set."""


def webhook_url():
    value = (os.getenv("TEAMS_WEBHOOK_URL") or "").split(" #")[0].strip()
    return value if value.lower().startswith("https://") else ""


def _post(payload):
    url = webhook_url()
    if not url:
        raise TeamsConfigurationError("TEAMS_WEBHOOK_URL is not set in .env")
    response = requests.post(url, json=payload, timeout=30)
    response.raise_for_status()
    try:
        return response.json() if response.text else {}
    except ValueError:
        return {"response": response.text}


def send_teams_message(message):
    """Plain text message (kept for the approval-summary callers)."""
    return send_teams_card("Maximo", None, [line for line in str(message).splitlines()], monospace=True)


def send_teams_card(title, subtitle, lines, monospace=False):
    """Adaptive Card: a bold title, an optional subtle subtitle and one text block per line.

    Lines may use the card's markdown subset: **bold**, _italic_, [label](url).
    """
    body = [{"type": "TextBlock", "text": title, "weight": "Bolder", "size": "Medium", "wrap": True}]
    if subtitle:
        body.append({"type": "TextBlock", "text": subtitle, "isSubtle": True, "wrap": True, "spacing": "None"})
    for line in lines:
        block = {"type": "TextBlock", "text": line or " ", "wrap": True, "spacing": "Small"}
        if monospace:
            block["fontType"] = "Monospace"
        body.append(block)
    card = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.4",
        "msteams": {"width": "Full"},
        "body": body,
    }
    return _post({
        "type": "message",
        "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": None,
                         "content": card}],
    })
