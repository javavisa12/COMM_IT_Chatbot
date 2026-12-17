import requests

from maximo_service import (
    HEADERS,
    get_purchase_order
)

href = (
    "https://web-all.manage.demo.apps.mas9.eam-commit.com/"
    "maximo/api/os/mxapipo/_MTEwNi8wL0JFREZPUkQ-"
)

url = f"{href}?lean=1"

response = requests.post(
    f"{href}?lean=1",
    headers={
        **HEADERS,
        "x-method-override": "PATCH",
        "patchtype": "MERGE",
        "Content-Type": "application/json"
    },
    json={
        "status": "APPR",
        "statusiface": True
    },
    verify=False
)

print("STATUS:", response.status_code)
print("BODY:", response.text)

updated = get_purchase_order("1106")

print(
    "UPDATED STATUS:",
    updated["member"][0]["status"]
)
print(
    "STATUS:",
    updated["member"][0]["status"]
)