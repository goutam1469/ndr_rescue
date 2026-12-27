import os
import threading
from contextlib import asynccontextmanager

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


@asynccontextmanager
async def lifespan(app: FastAPI):

    # Run the outbox and reminder workers inside the web app,
    # because Render's free plan allows only one process.
    if os.getenv("RUN_WORKERS", "true").lower() == "true":

        from workers.outbox_worker import run_loop as outbox_loop
        from workers.reminder_worker import main as reminder_loop

        threading.Thread(target=outbox_loop, daemon=True).start()
        threading.Thread(target=reminder_loop, daemon=True).start()

    yield


app = FastAPI(title="Delivery Support", lifespan=lifespan)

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


@app.get("/health")
def health():

    return {"status": "ok"}