"""Starts the FastAPI app and connects the routes.

Run:  uvicorn app.main:app --port 8000
Then expose it with a tunnel (cloudflared / ngrok) and give Meta or Vonage its URL:
  https://<tunnel>/webhook          Meta
  https://<tunnel>/vonage/inbound   Vonage's sandbox (and /vonage/status)
"""

import logging
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config import get_settings
from app.store import get_store
from app.whatsapp.channel import on_vonage
from app.whatsapp.vonage_webhook import router as vonage_router
from app.whatsapp.webhook import answer_leftovers
from app.whatsapp.webhook import router as whatsapp_router

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Runs once when the server starts."""
    get_store().clean_up()
    secret = "vonage_signature_secret" if on_vonage() else "whatsapp_app_secret"
    if not getattr(get_settings(), secret):
        log.warning("%s is not set: anyone who knows the URL can pretend to be WhatsApp", secret.upper())
    # In the background, so new messages don't wait for old ones
    threading.Thread(target=answer_leftovers, daemon=True).start()
    yield


app = FastAPI(title="Mehman Concierge", lifespan=lifespan)
app.include_router(whatsapp_router)  # Meta Cloud API:  /webhook
app.include_router(vonage_router)  # Vonage sandbox:  /vonage/inbound, /vonage/status


@app.get("/")
def health() -> dict:
    """Quick check that the server (and the tunnel) is up."""
    return {"status": "ok", "service": "mehman-concierge"}
