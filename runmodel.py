print("starting server...")

from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from transformers import AutoTokenizer, AutoModelForCausalLM
from transformers import TextIteratorStreamer
import os
import threading
import torch
import uvicorn

MODEL_PATH = os.getenv(
    "LLM_MODEL_PATH",
    "/home/aiadmin/Chatbot/models/Qwen2.5-Coder-7B-Instruct",
)
LLM_PORT = int(os.getenv("LLM_PORT", "8001"))
LLM_MAX_NEW_TOKENS = int(os.getenv("LLM_MAX_NEW_TOKENS", "1024"))

print("Loading tokenizer...")

tokenizer = AutoTokenizer.from_pretrained(
    MODEL_PATH,
    trust_remote_code=True
)

print("Loading model...")

model = AutoModelForCausalLM.from_pretrained(
    MODEL_PATH,
    torch_dtype=torch.bfloat16,
    device_map="auto",
    trust_remote_code=True
)

print("Model loaded successfully")

app = FastAPI()


DEFAULT_SYSTEM_PROMPT = (
    "Answer the user's question directly. Use uploaded document "
    "context when it is relevant, but answer general knowledge "
    "questions normally. Do not refuse a question merely because "
    "it is unrelated to the uploaded documents."
)


class ChatRequest(BaseModel):
    message: str
    messages: list[dict] | None = None


def _build_chat_messages(request: ChatRequest):
    if request.messages:
        cleaned = [
            {"role": m.get("role", "user"), "content": str(m.get("content", ""))}
            for m in request.messages
            if m.get("content")
        ]
        if cleaned:
            if cleaned[0]["role"] != "system":
                cleaned.insert(0, {"role": "system", "content": DEFAULT_SYSTEM_PROMPT})
            return cleaned

    return [
        {"role": "system", "content": DEFAULT_SYSTEM_PROMPT},
        {"role": "user", "content": request.message},
    ]


@app.get("/")
@app.get("/health")
def root():

    return {
        "status": "running",
        "model": os.path.basename(MODEL_PATH),
    }


@app.post("/chat")
def chat(request: ChatRequest):

    messages = _build_chat_messages(request)

    text = tokenizer.apply_chat_template(
        messages,
        tokenize=False,
        add_generation_prompt=True
    )

    inputs = tokenizer(
        text,
        return_tensors="pt"
    ).to(model.device)

    with torch.inference_mode():
        outputs = model.generate(
            **inputs,
            max_new_tokens=LLM_MAX_NEW_TOKENS,
            temperature=0.1,
            do_sample=True
        )

    generated = outputs[0][inputs.input_ids.shape[-1]:]

    answer = tokenizer.decode(
        generated,
        skip_special_tokens=True
    )

    return {
        "response": answer
    }


@app.post("/chat/stream")
def chat_stream(request: ChatRequest):

    messages = _build_chat_messages(request)

    text = tokenizer.apply_chat_template(
        messages,
        tokenize=False,
        add_generation_prompt=True
    )

    inputs = tokenizer(
        text,
        return_tensors="pt"
    ).to(model.device)

    streamer = TextIteratorStreamer(
        tokenizer,
        skip_prompt=True,
        skip_special_tokens=True
    )

    generation_args = {
        **inputs,
        "streamer": streamer,
        "max_new_tokens": LLM_MAX_NEW_TOKENS,
        "temperature": 0.2,
        "do_sample": True
    }

    def _run_generate():
        with torch.inference_mode():
            model.generate(**generation_args)

    generation_thread = threading.Thread(
        target=_run_generate,
        daemon=True
    )
    generation_thread.start()

    def generate_chunks():

        for chunk in streamer:
            yield chunk

    return StreamingResponse(
        generate_chunks(),
        media_type="text/plain"
    )


if __name__ == "__main__":

    print(f"Starting server on port {LLM_PORT}")

    uvicorn.run(
        app,
        host="0.0.0.0",
        port=LLM_PORT
    )

    