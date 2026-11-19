import requests
import warnings
import os
from dotenv import load_dotenv

warnings.filterwarnings("ignore")

load_dotenv()
URL = os.getenv("MAXIMO_MCP_URL")

payload = {
    "jsonrpc": "2.0",
    "id": 2,
    "method": "tools/list",
    "params": {}
}

response = requests.post(
    URL,
    json=payload,
    headers={
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream"
    },
    verify=False
)

print(response.status_code)
print(response.text)