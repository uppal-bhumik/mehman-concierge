"""Starts the FastAPI app and connects the routes.

Run:  uvicorn app.main:app --port 8000
Then expose it with a tunnel (cloudflared / ngrok) and give Meta its URL:
  https://<tunnel>/webhook
"""

import logging
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config import get_settings
from app.store import get_store
from app.whatsapp.webhook import answer_leftovers
from app.whatsapp.webhook import router as whatsapp_router

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Runs once when the server starts."""
    get_store().clean_up()
    if not get_settings().whatsapp_app_secret:
        log.warning("WHATSAPP_APP_SECRET is not set: anyone who knows the URL can pretend to be WhatsApp")
    # In the background, so new messages don't wait for old ones
    threading.Thread(target=answer_leftovers, daemon=True).start()
    yield


app = FastAPI(title="Mehman Concierge", lifespan=lifespan)
app.include_router(whatsapp_router)  # Meta Cloud API:  /webhook


@app.get("/")
def health() -> dict:
    """Quick check that the server (and the tunnel) is up."""
    return {"status": "ok", "service": "mehman-concierge"}
