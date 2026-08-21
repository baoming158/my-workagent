import os
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, FileResponse
from pydantic import BaseModel
import json
from agent import run_agent

app = FastAPI(title="Mini Agent Workbench")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

FRONTEND_HTML = os.path.join(
    os.path.dirname(__file__), "..", "frontend", "index.html"
)

SCREENSHOTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "screenshots")
os.makedirs(SCREENSHOTS_DIR, exist_ok=True)


class ChatRequest(BaseModel):
    message: str


@app.get("/")
def index():
    return FileResponse(FRONTEND_HTML)


@app.post("/chat")
def chat(req: ChatRequest):
    def event_stream():
        for evt in run_agent(req.message):
            yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.get("/screenshots/{filename}")
def get_screenshot(filename: str):
    # 防目录穿越
    if "/" in filename or "\\" in filename or ".." in filename:
        return {"error": "invalid filename"}
    path = os.path.join(SCREENSHOTS_DIR, filename)
    if not os.path.isfile(path):
        return {"error": "not found"}
    return FileResponse(path, media_type="image/png")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
