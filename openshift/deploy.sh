#!/usr/bin/env bash
# Build and deploy the chatbot to OpenShift. Run from the project folder after
# `oc login`:
#
#   ./openshift/deploy.sh [project-name] [llm-server-url]
#
# Defaults: project "comm-it-chatbot", model server http://10.10.100.50:8001
# (this VM). Safe to run again: it updates what already exists.
set -euo pipefail
cd "$(dirname "$0")/.."

PROJECT="${1:-comm-it-chatbot}"
LLM_URL="${2:-http://10.10.100.50:8001}"

oc whoami >/dev/null || { echo "Not logged in. Run 'oc login ...' first."; exit 1; }

# 1. Project (namespace) to hold everything.
oc project "$PROJECT" >/dev/null 2>&1 || oc new-project "$PROJECT"

# 2. Your .env becomes a Secret (never part of the image).
oc create secret generic chatbot-env --from-file=.env=.env \
  --dry-run=client -o yaml | oc apply -f -

# 3. A build that runs on the cluster, so no Docker/Podman is needed here.
if ! oc get bc/chatbot >/dev/null 2>&1; then
  oc new-build --name chatbot --binary --strategy docker
fi
oc set image-lookup chatbot

# Upload only the source (no venvs, models, secrets or local data).
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
tar -czf "$TMP/src.tgz" --anchored \
  --exclude-from=<(sed -e '/^#/d' -e '/^$/d' -e 's#^#./#' .dockerignore) -C . .
oc start-build chatbot --from-archive="$TMP/src.tgz" --follow

# 4. Storage, app, service and public route.
sed "s#http://10.10.100.50:8001#$LLM_URL#" openshift/chatbot.yaml | oc apply -f -
oc rollout status deploy/chatbot --timeout=300s

echo
echo "Chatbot URL: https://$(oc get route chatbot -o jsonpath='{.spec.host}')"
