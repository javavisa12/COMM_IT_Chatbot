"""Provide the client used to call the local language-model service."""

import os
import requests


LLM_SERVER_URL = os.getenv("LLM_SERVER_URL", "http://localhost:8001").strip().rstrip("/")
LLM_REQUEST_TIMEOUT = int(os.getenv("LLM_REQUEST_TIMEOUT", "300"))


class LLMClient:
    """HTTP client for the local Transformers model server on port 8001."""

    def __init__(self, base_url: str | None = None):
        self.base_url = (base_url or LLM_SERVER_URL).rstrip("/")
        self._session = requests.Session()

    def _payload(self, messages):
        prompt = messages[-1]["content"]
        payload = {"message": prompt}
        if len(messages) > 1:
            payload["messages"] = messages
        return payload

    def create_chat_completion_stream(self, messages):
        """Yield response text chunks from the model's streaming endpoint."""

        with self._session.post(
            f"{self.base_url}/chat/stream",
            json=self._payload(messages),
            timeout=LLM_REQUEST_TIMEOUT,
            stream=True,
        ) as response:
            response.raise_for_status()

            for chunk in response.iter_content(
                chunk_size=1,
                decode_unicode=True,
            ):
                if chunk:
                    yield chunk

    def create_chat_completion(self, messages):
        """Return a non-streaming response in the app's chat-completion format."""

        response = self._session.post(
            f"{self.base_url}/chat",
            json=self._payload(messages),
            timeout=LLM_REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        data = response.json()

        return {
            "choices": [
                {
                    "message": {
                        "content": data["response"],
                    }
                }
            ]
        }

    def is_healthy(self, timeout: float = 1.5) -> bool:
        try:
            response = self._session.get(f"{self.base_url}/", timeout=timeout)
            return response.ok
        except requests.RequestException:
            return False


llm = LLMClient()
