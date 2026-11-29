"""Floating chat assistant: POST /chat. Uses Google Gemini (free tier) if GEMINI_API_KEY is set,
otherwise xAI Grok if GROK_API_KEY is set."""

import json
import os
import socket
import traceback
import urllib.error
import urllib.request

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

router = APIRouter(tags=["chat"])

SYSTEM = (
    "You are the assistant inside clipping.in, a video clipping app. Help users upload videos, "
    "choose clip length, count and format (vertical crop, vertical with blur, original shape), "
    "publish or unpublish clips, generate invoices (Rs 15 per published clip) and use the earnings "
    "calculator. Keep answers short and practical."
)
GEMINI_MODELS = ["gemini-2.5-flash", "gemini-2.0-flash", "gemini-flash-latest"]


class Turn(BaseModel):
    role: str
    content: str = Field(max_length=4000)


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    history: list[Turn] = []


def _post(url: str, payload: dict, headers: dict, timeout: int = 60):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def _detail(e: urllib.error.HTTPError) -> str:
    try:
        raw = json.load(e)
        d = raw.get("error") if isinstance(raw, dict) else ""
        d = d.get("message") if isinstance(d, dict) else d
        return str(d or "")[:220]
    except Exception:  # noqa: BLE001
        return ""


def _gemini(key: str, history: list, message: str) -> str:
    contents = [{"role": "model" if t.role == "assistant" else "user", "parts": [{"text": t.content}]}
                for t in history[-10:] if t.role in ("user", "assistant")]
    contents.append({"role": "user", "parts": [{"text": message}]})
    payload = {"systemInstruction": {"parts": [{"text": SYSTEM}]}, "contents": contents}
    models = [os.environ["GEMINI_MODEL"]] if os.environ.get("GEMINI_MODEL") else GEMINI_MODELS
    last = ""
    for m in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"
        body = dict(payload)
        if "2.5" in m:  # skip slow "thinking" for quick chat replies
            body["generationConfig"] = {"thinkingConfig": {"thinkingBudget": 0}, "maxOutputTokens": 600}
        else:
            body["generationConfig"] = {"maxOutputTokens": 600}
        try:
            data = _post(url, body, {"x-goog-api-key": key}, timeout=25)
            try:
                parts = data["candidates"][0]["content"]["parts"]
            except (KeyError, IndexError):
                why = (data.get("promptFeedback") or {}).get("blockReason") or json.dumps(data)[:200]
                raise HTTPException(502, f"Gemini gave no answer: {why}")
            return "".join(p.get("text", "") for p in parts) or "(empty reply)"
        except (TimeoutError, socket.timeout):
            last = f"{m} timed out"
            continue
        except urllib.error.HTTPError as e:
            last = _detail(e)
            if e.code == 404:  # model name not available, try the next one
                continue
            if e.code in (400, 401, 403):
                raise HTTPException(502, f"Gemini rejected the request: {last or e.code}. Check GEMINI_API_KEY.")
            if e.code == 429:
                raise HTTPException(502, "Free limit reached. Wait a minute and try again.")
            raise HTTPException(502, f"Gemini error ({e.code}): {last}")
    raise HTTPException(502, f"No Gemini model worked. {last}")


def _grok(key: str, history: list, message: str) -> str:
    msgs = [{"role": "system", "content": SYSTEM}]
    msgs += [{"role": t.role, "content": t.content} for t in history[-10:] if t.role in ("user", "assistant")]
    msgs.append({"role": "user", "content": message})
    try:
        data = _post("https://api.x.ai/v1/chat/completions",
                     {"model": os.environ.get("GROK_MODEL", "grok-4.7"), "messages": msgs},
                     {"Authorization": f"Bearer {key}"})
        return data["choices"][0]["message"]["content"]
    except urllib.error.HTTPError as e:
        d = _detail(e)
        raise HTTPException(502, f"Grok error ({e.code}): {d}" if d else f"Grok error ({e.code}).")


@router.post("/chat")
def chat(body: ChatIn):
    gem = os.environ.get("GEMINI_API_KEY", "").strip()
    grok = os.environ.get("GROK_API_KEY", "").strip()
    if not gem and not grok:
        raise HTTPException(503, "Chat is off. Set GEMINI_API_KEY (free) in launch_clipping.bat and restart.")
    try:
        reply = _gemini(gem, body.history, body.message) if gem else _grok(grok, body.history, body.message)
        return {"reply": reply}
    except HTTPException:
        raise
    except urllib.error.URLError as e:
        traceback.print_exc()
        raise HTTPException(502, f"Network problem: {getattr(e, 'reason', e)}")
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        raise HTTPException(502, f"Chat failed: {type(e).__name__}: {str(e)[:200]}")
