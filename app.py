"""
Ashoka NotebookLM backend - notebooklm-py
POST /ask {"question": "..."} -> NotebookLM answer from your Ashoka notebook.

Notebook ID: df326868-f8a1-4ff3-9c4d-df537c70bc91
Title: सम्राट अशोक को जानो

Run locally:
  pip install -r requirements.txt
  notebooklm login
  uvicorn app:app --host 0.0.0.0 --port 8000

Auth: notebooklm-py reads its storage from ~/.notebooklm/storage_state.json
On Render, set env var NOTEBOOKLM_AUTH_JSON to the full contents of that
file (Render Dashboard > Environment > Secret File / env var). Never put
that file in GitHub.
"""
import os
import re
import time
import asyncio
from collections import defaultdict

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

NOTEBOOK_ID = os.environ.get(
    "NOTEBOOK_ID", "df326868-f8a1-4ff3-9c4d-df537c70bc91"
)
# Simple protection: set this in Render, leave empty for local testing.
# The GitHub Pages site does NOT send this key - the backend only checks
# Origin / rate limit. For a public site, put Cloudflare in front later.
MAX_PER_HOUR_PER_IP = int(os.environ.get("MAX_PER_HOUR_PER_IP", "10"))

# On Render, NOTEBOOKLM_AUTH_JSON holds the full storage_state.json.
# Write it to the paths notebooklm-py expects so /ask can authenticate.
_AUTH_JSON = os.environ.get("NOTEBOOKLM_AUTH_JSON", "")
if _AUTH_JSON:
    try:
        _home = os.path.expanduser("~")
        for _p in (
            os.path.join(_home, ".notebooklm", "profiles", "default", "storage_state.json"),
            os.path.join(_home, ".notebooklm", "storage_state.json"),
        ):
            os.makedirs(os.path.dirname(_p), exist_ok=True)
            with open(_p, "w", encoding="utf-8") as _f:
                _f.write(_AUTH_JSON)
    except Exception:
        pass

app = FastAPI(title="Ashoka NotebookLM API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["POST", "GET"],
    allow_headers=["*"],
)

class AskRequest(BaseModel):
    question: str

_lock = asyncio.Lock()
_cache = {}
_hits = defaultdict(list)

def _clean_answer(answer: str) -> str:
    """Remove NotebookLM's trailing follow-up offer (quiz / summary /
    'Would you like me to...' line) so the answer ends with the answer."""
    offer_re = re.compile(
        r"(would you like|shall i|do you want|can i create|want me to|"
        r"let me know if|interested in|क्या आप चाहते|क्या मैं|क्या आपको चाहिए|"
        r"क्या आप चाहेंगे)",
        re.IGNORECASE,
    )
    text = answer.strip()
    # Repeatedly drop the last block if it is a follow-up offer.
    for _ in range(3):
        parts = re.split(r"\n\s*\n", text.strip())
        if not parts:
            break
        last = parts[-1].strip()
        if offer_re.search(last) or last.startswith(("🧩", "💡", "❓", "🙋")):
            parts = parts[:-1]
            text = "\n\n".join(parts).strip()
            continue
        # Offer as a single trailing line after a --- separator.
        lines = text.strip().splitlines()
        last_line = lines[-1].strip() if lines else ""
        if offer_re.search(last_line):
            lines = lines[:-1]
            text = "\n".join(lines).strip()
            continue
        break
    # Drop a trailing --- left behind after removing the offer.
    text = re.sub(r"\n\s*---+\s*$", "", text.strip())
    return text.strip()

def _rate_ok(ip: str) -> bool:
    now = time.time()
    lst = [t for t in _hits[ip] if now - t < 3600]
    _hits[ip] = lst
    if len(lst) >= MAX_PER_HOUR_PER_IP:
        return False
    lst.append(now)
    _hits[ip] = lst
    return True

@app.get("/")
def root():
    return {"ok": True, "notebook": NOTEBOOK_ID, "service": "ashoka-notebooklm-py"}

@app.get("/health")
def health():
    return {"ok": True, "notebook_id": NOTEBOOK_ID}

@app.post("/ask")
async def ask(req: Request, body: AskRequest):
    q = (body.question or "").strip()
    if not q:
        return {"ok": False, "error": "सवाल खाली है। पहले सवाल लिखो।"}
    if len(q) > 500:
        return {"ok": False, "error": "सवाल बहुत लंबा है। 500 अक्षर से कम लिखो।"}

    ip = req.client.host if req.client else "unknown"
    if not _rate_ok(ip):
        return {
            "ok": False,
            "error": "आज की सीमा पूरी हो गई। थोड़ी देर बाद फिर कोशिश करो।",
        }

    key = q.lower()
    if key in _cache:
        return {"ok": True, "answer": _cache[key], "cached": True}

    # One question at a time - notebooklm-py client is not thread-safe
    # and NotebookLM itself is slow (5-40 sec per answer).
    async with _lock:
        if key in _cache:
            return {"ok": True, "answer": _cache[key], "cached": True}
        try:
            from notebooklm import NotebookLMClient

            async with NotebookLMClient.from_storage() as client:
                result = await client.chat.ask(NOTEBOOK_ID, q)
        except Exception as e:
            return {
                "ok": False,
                "error": (
                    "जवाब नहीं मिला। सर्वर बंद है या लॉगिन खत्म हो गया है। "
                    "थोड़ी देर बाद दोबारा कोशिश करो।"
                ),
            }

    # result.answer is the documented shape; be tolerant of other shapes
    answer = ""
    citations = []
    try:
        answer = getattr(result, "answer", "") or ""
        if not answer and isinstance(result, dict):
            answer = result.get("answer", "") or result.get("text", "") or ""
        if not answer:
            answer = str(result)
        citations = getattr(result, "citations", []) or []
        if isinstance(result, dict):
            citations = result.get("citations", []) or []
    except Exception:
        answer = str(result)

    answer = answer.strip()
    answer = _clean_answer(answer)
    if not answer:
        return {"ok": False, "error": "खाली जवाब मिला। दोबारा कोशिश करो।"}

    # Cache it - same question dobara puche to NotebookLM quota bachegi
    if len(_cache) > 200:
        _cache.clear()
    _cache[key] = answer
    return {"ok": True, "answer": answer, "citations": citations, "cached": False}
