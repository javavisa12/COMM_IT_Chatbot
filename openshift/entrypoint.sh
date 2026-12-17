#!/bin/sh
# Prepare the persistent volume, then start the chatbot.
set -e
mkdir -p /var/chatbot/chats /var/chatbot/uploads /var/chatbot/data /var/chatbot/knowledge
if [ ! -f /var/chatbot/knowledge/knowledge.sqlite3 ] && [ -d /opt/app-root/seed/knowledge ]; then
    cp -r /opt/app-root/seed/knowledge/. /var/chatbot/knowledge/
fi
touch /var/chatbot/audit.log
exec python app.py
