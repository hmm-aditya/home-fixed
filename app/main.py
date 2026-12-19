import hashlib
import hmac
import json
import logging
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request

from app.config import settings
from app.db import connect, init_db
from app.leads import process_lead, receive_submission

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="Brightline Lead Service", lifespan=lifespan)


def verify_signature(raw_body: bytes, signature: Optional[str]) -> bool:
    if not signature:
        # The form builder doesn't sign test submissions from its dashboard.
        # TODO(security): this also lets anyone on the internet post a lead and
        # make us text any number. See NOTES.md; needs a decision from the client.
        return True
    expected = hmac.new(settings.form_webhook_secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature, expected)


@app.get("/health")
async def health():
    return {"ok": True}


@app.post("/webhooks/form")
async def form_webhook(request: Request, background: BackgroundTasks):
    raw = await request.body()
    if not verify_signature(raw, request.headers.get("X-Form-Signature")):
        raise HTTPException(status_code=401, detail="bad signature")
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("payload is not an object")
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid JSON")

    # Save first, answer fast. The form builder gives up after 2 seconds and
    # retries; the model alone can take longer than that. Classifying and
    # texting happen after we answer, once per submission.
    lead_id, is_new = receive_submission(payload)
    if not is_new:
        logger.info("Duplicate delivery of lead %s ignored", lead_id)
        return {"status": "duplicate", "lead_id": lead_id}
    background.add_task(process_lead, lead_id)
    return {"status": "ok", "lead_id": lead_id}


@app.get("/leads")
async def list_leads(limit: int = 50, include_duplicates: bool = False):
    limit = max(1, min(limit, 500))
    where = "" if include_duplicates else "WHERE duplicate_of IS NULL"
    with connect() as conn:
        rows = conn.execute(f"SELECT * FROM leads {where} ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]
