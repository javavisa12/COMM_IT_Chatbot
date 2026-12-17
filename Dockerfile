# Container image for the COMM_IT AI chatbot web app (app.py, port 8000).
# The local model server (runmodel.py) is NOT in this image; the app reaches it
# over HTTP through LLM_SERVER_URL.
FROM registry.access.redhat.com/ubi9/python-312:latest

WORKDIR /opt/app-root/src

# The web app does not need torch/transformers (only runmodel.py does), so leave
# them out to keep the image small.
COPY requirements.txt .
RUN grep -viE '^(torch|transformers)\b' requirements.txt > requirements-web.txt \
 && pip install --no-cache-dir -r requirements-web.txt

COPY . .

# Everything the app writes (SQLite DBs, uploads, audit log) lives on one
# persistent volume mounted at /var/chatbot. The app uses relative paths, so we
# point them there with symlinks. The shipped knowledge index is kept as a seed
# that is copied onto the volume the first time.
USER 0
RUN mkdir -p /opt/app-root/seed /var/chatbot \
 && mv knowledge /opt/app-root/seed/knowledge \
 && rm -rf chats uploads data audit.log \
 && for d in chats uploads data knowledge; do ln -s /var/chatbot/$d $d; done \
 && ln -s /var/chatbot/audit.log audit.log \
 && chmod +x openshift/entrypoint.sh \
 && chgrp -R 0 /opt/app-root /var/chatbot \
 && chmod -R g=u /opt/app-root /var/chatbot
# OpenShift runs containers as a random UID in group 0.
USER 1001

EXPOSE 8000
ENV PYTHONUNBUFFERED=1
CMD ["openshift/entrypoint.sh"]
