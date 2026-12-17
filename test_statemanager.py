# test_statemanager.py

import requests
import warnings

from maximo_service import API_KEYp

warnings.filterwarnings("ignore")

URL = "https://web-mcp.manage.demo.apps.mas9.eam-commit.com/mcp"

headers = {
    "apikey": API_KEY,
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream"
}

payload = {
    "jsonrpc": "2.0",
    "id": 10,
    "method": "tools/call",
    "params": {
        "name": "apischema",
        "arguments": {
            "api": "MXAPISTATEMANAGER"
        }
    }
}

response = requests.post(
    URL,
    json=payload,
    headers=headers,
    verify=False
)

print(response.text)