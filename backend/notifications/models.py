from dataclasses import dataclass
from typing import Optional

@dataclass
class Notification:

    title: str

    message: str

    priority: str = "NORMAL"

    channel: str = "teams"

    recipient: Optional[str] = None