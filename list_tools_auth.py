import requests
import warnings

from maximo_service import API_KEY

warnings.filterwarnings("ignore")

URL = "https://web-mcp.manage.demo.apps.mas9.eam-commit.com/mcp"

headers = {
    "apikey": API_KEY,
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream"
}

# Step 1: Initialize MCP session
init_payload = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "clientInfo": {
            "name": "maximo-test",
            "version": "1.0"
        },
        "capabilities": {}
    }
}

init_response = requests.post(
    URL,
    json=init_payload,
    headers=headers,
    verify=False
)

print("INITIALIZE STATUS:")
print(init_response.status_code)
print(init_response.text)

print("\n" + "=" * 80 + "\n")

# Step 2: List tools
tools_payload = {
    "jsonrpc": "2.0",
    "id": 2,
    "method": "tools/list",
    "params": {}
}

tools_response = requests.post(
    URL,
    json=tools_payload,
    headers=headers,
    verify=False
)

print("TOOLS STATUS:")
print(tools_response.status_code)
print(tools_response.text)