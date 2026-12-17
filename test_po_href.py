# test_po_href.py

import requests
from maximo_service import HEADERS

href = (
    "https://web-all.manage.demo.apps.mas9.eam-commit.com/"
    "maximo/api/os/mxapipo/_MTEwNi8wL0JFREZPUkQ-"
)

payload = {
    "description": "api update test",
}

response = requests.post(
    href,
    headers={
        **HEADERS,
        "x-method-override": "PATCH",
        "Content-Type": "application/json"
    },
    json=payload,
    verify=False
)

from maximo_service import get_purchase_order

po = get_purchase_order("1106")

print(
    po["member"][0]["description"]
)


print(response.status_code)
print(response.text)