import requests
from maximo_service import HEADERS

href = (
    "https://web-all.manage.demo.apps.mas9.eam-commit.com/"
    "maximo/api/os/mxapipo/_MTEwNi8wL0JFREZPUkQ-"
)

response = requests.post(
    href,
    headers={
        **HEADERS,
        "x-method-override": "PATCH",
        "patchtype": "MERGE",
        "Content-Type": "application/json"
    },
    json={
        "description": "API UPDATE TEST"
    },
    verify=False
)

print("STATUS:", response.status_code)
print("BODY:", response.text)
print("HEADERS:", response.headers)