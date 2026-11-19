import requests

BOT_TOKEN = "XXXXX"

CHAT_ID = "XXXXX"


def send_telegram_message(message):

    url = (
        f"https://api.telegram.org/"
        f"bot{BOT_TOKEN}/sendMessage"
    )

    requests.post(
        url,
        json={
            "chat_id": CHAT_ID,
            "text": message
        },
        timeout=30
    )
