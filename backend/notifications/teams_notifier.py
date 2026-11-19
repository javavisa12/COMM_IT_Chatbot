import requests

TEAMS_WEBHOOK = "YOUR_WEBHOOK_HERE"


def send_teams_message(message):

    payload = {
        "text": message
    }

    response = requests.post(
        TEAMS_WEBHOOK,
        json=payload,
        timeout=30
    )

    response.raise_for_status()

    return response.json() if response.text else {}
