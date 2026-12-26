import os
from dotenv import load_dotenv

from fastapi import FastAPI
from fastapi.responses import FileResponse

from .database import ROOT, init_db


# Load environment variables before importing the
# chat router, which imports the Gemini orchestrator.
load_dotenv(ROOT / ".env")

from .chat import router as chat_router
from .ops import router as ops_router
from .eval import router as eval_router


init_db()

app = FastAPI(title="Delivery Support")

app.include_router(chat_router)
app.include_router(ops_router)

# Evaluation endpoints are disabled by default
if os.getenv("ENABLE_EVAL", "false").lower() == "true":
    app.include_router(eval_router)

@app.get("/")
def index():

    return FileResponse(
        ROOT / "frontend" / "index.html"
    )


@app.get("/ops")
def ops_page():

    return FileResponse(
        ROOT / "ops" / "index.html"
    )