"""Send email through Microsoft Graph (default) or SMTP.

Graph (MAIL_TRANSPORT=graph) needs an Entra ID app registration with the
*application* permission Mail.Send (admin consented):
    GRAPH_TENANT_ID, GRAPH_CLIENT_ID, GRAPH_CLIENT_SECRET, MAIL_FROM

SMTP (MAIL_TRANSPORT=smtp):
    SMTP_HOST, SMTP_PORT (587), SMTP_USER, SMTP_PASSWORD, SMTP_STARTTLS (true), MAIL_FROM
"""

import os
import smtplib
import threading
import time
from email.message import EmailMessage

import requests


class MailConfigurationError(RuntimeError):
    """Raised when the mail transport is not configured."""


_token_lock = threading.Lock()
_token_cache = {"value": None, "expires": 0.0}


def _env(name, default=""):
    return (os.getenv(name) or default).split(" #")[0].strip()


def _require(*names):
    missing = [n for n in names if not _env(n)]
    if missing:
        raise MailConfigurationError(f"Missing in .env: {', '.join(missing)}")


def _graph_token():
    with _token_lock:
        if _token_cache["value"] and time.time() < _token_cache["expires"] - 60:
            return _token_cache["value"]

        response = requests.post(
            f"https://login.microsoftonline.com/{_env('GRAPH_TENANT_ID')}/oauth2/v2.0/token",
            data={
                "client_id": _env("GRAPH_CLIENT_ID"),
                "client_secret": _env("GRAPH_CLIENT_SECRET"),
                "scope": "https://graph.microsoft.com/.default",
                "grant_type": "client_credentials",
            },
            timeout=30,
        )
        if not response.ok:
            raise RuntimeError(f"Graph token request failed: HTTP {response.status_code} {response.text[:300]}")
        data = response.json()
        _token_cache["value"] = data["access_token"]
        _token_cache["expires"] = time.time() + int(data.get("expires_in", 3600))
        return _token_cache["value"]


def _send_graph(recipients, subject, html_body):
    _require("GRAPH_TENANT_ID", "GRAPH_CLIENT_ID", "GRAPH_CLIENT_SECRET", "MAIL_FROM")
    response = requests.post(
        f"https://graph.microsoft.com/v1.0/users/{_env('MAIL_FROM')}/sendMail",
        headers={"Authorization": f"Bearer {_graph_token()}"},
        json={
            "message": {
                "subject": subject,
                "body": {"contentType": "HTML", "content": html_body},
                "toRecipients": [{"emailAddress": {"address": r}} for r in recipients],
            },
            "saveToSentItems": True,
        },
        timeout=30,
    )
    if response.status_code != 202:
        raise RuntimeError(f"Graph sendMail failed: HTTP {response.status_code} {response.text[:300]}")


def _send_smtp(recipients, subject, html_body):
    _require("SMTP_HOST", "MAIL_FROM")
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = _env("MAIL_FROM")
    message["To"] = ", ".join(recipients)
    message.set_content("This message requires an HTML-capable email client.")
    message.add_alternative(html_body, subtype="html")

    with smtplib.SMTP(_env("SMTP_HOST"), int(_env("SMTP_PORT", "587")), timeout=30) as smtp:
        if _env("SMTP_STARTTLS", "true").lower() in ("1", "true", "yes"):
            smtp.starttls()
        if _env("SMTP_USER"):
            smtp.login(_env("SMTP_USER"), _env("SMTP_PASSWORD"))
        smtp.send_message(message)


def send_mail(recipients, subject, html_body):
    transport = _env("MAIL_TRANSPORT", "graph").lower()
    if transport == "graph":
        return _send_graph(recipients, subject, html_body)
    if transport == "smtp":
        return _send_smtp(recipients, subject, html_body)
    raise MailConfigurationError(f"Unknown MAIL_TRANSPORT '{transport}' (use graph or smtp)")
