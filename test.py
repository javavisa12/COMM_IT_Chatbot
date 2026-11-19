import requests
import warnings

from maximo_service import API_KEY

warnings.filterwarnings("ignore")

URL = "https://web-mcp.manage.demo.apps.mas9.eam-commit.com/mcp"

payload = {
    "jsonrpc": "2.0",
    "id": 3,
    "method": "tools/call",
    "params": {
        "name": "apischema",
        "arguments": {
            "api": "MXAPIPO"
        }
    }
}

headers = {
    "apikey": API_KEY,
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream"
}

response = requests.post(
    URL,
    json=payload,
    headers=headers,
    verify=False
)

print("STATUS:", response.status_code)
print("BODY:")
print(response.text)