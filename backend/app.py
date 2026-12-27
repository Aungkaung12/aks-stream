"""
AKS STREAM backend (FastAPI).

Security model
--------------
* Every secret / deployment-specific value comes from the environment:
  GEMINI_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_API_ID, TELEGRAM_API_HASH,
  FIREBASE_SERVICE_ACCOUNT_JSON, WEBHOOK_SECRET, OWNER_TG_ID,
  SPLIT_MINUTES, ENABLE_TELETHON, PORT.
  Nothing secret is hard-coded in this file.
* The Firebase Admin SDK (service account) is the only writer of VIP
  entitlements, orders' status and payment_logs. Firestore rules keep
  clients from touching those fields (see ../firestore.rules).
* Payment auto-approval is strict: the transaction id extracted from the
  receipt must exist in payment_logs, must be unused, and BOTH the logged
  amount and the receipt amount must be >= the server-side plan price.
  Anything else stays pending for manual owner approval in Telegram.

Optional Telethon worker (ENABLE_TELETHON=1)
--------------------------------------------
When the owner forwards a poster + video to the bot, the video is
downloaded and split locally with FFmpeg (`-c copy`, segment muxer) into
SPLIT_MINUTES parts, and a draft `series` document is created in
Firestore. LIMITATION: there is no free/object storage attached to this
service, so the split files stay on the container's local (ephemeral)
disk and are NOT publicly reachable. Episodes are published only via
the Owner Panel device-upload flow (📱 Video တင်ရန်); the owner is
notified of exactly that in Telegram.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

try:  # Firebase is required in production, but the app must still boot
    # (and report degraded health) if it is unavailable/misconfigured.
    import firebase_admin
    from firebase_admin import auth as fb_auth
    from firebase_admin import credentials, firestore
except Exception:  # pragma: no cover - import guard
    firebase_admin = None  # type: ignore[assignment]
    fb_auth = None  # type: ignore[assignment]
    credentials = None  # type: ignore[assignment]
    firestore = None  # type: ignore[assignment]

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("aks-stream")

# --------------------------------------------------------------------------
# Constants / plan table (server-side source of truth for prices)
# --------------------------------------------------------------------------

OWNER_UID = "kTcW3psTxAbiovhTIfdSVI7XR8Q2"  # public Firebase uid, not a secret
LIFETIME_UNTIL_MS = 253402300799000  # 9999-12-31T23:59:59Z in epoch ms
DAY_MS = 86_400_000
MAX_RECEIPT_BYTES = 8 * 1024 * 1024          # ~8 MB decoded receipt limit
MAX_BODY_BYTES = 12 * 1024 * 1024            # body ceiling (8MB upload chunk + headroom)
GEMINI_MODEL = "gemini-3-flash-preview"
GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    f"{GEMINI_MODEL}:generateContent"
)

# plan_id -> {tier: vip1|vip2|both, price: MMK, days: int|None(lifetime), label}
PLANS: dict[str, dict[str, Any]] = {
    "vip1_1m":   {"tier": "vip1", "price": 10000, "days": 30,   "label": "VIP 1 - 1 Month"},
    "vip1_2m":   {"tier": "vip1", "price": 12000, "days": 60,   "label": "VIP 1 - 2 Months"},
    "vip1_5m":   {"tier": "vip1", "price": 15000, "days": 150,  "label": "VIP 1 - 5 Months"},
    "vip1_1y":   {"tier": "vip1", "price": 18000, "days": 365,  "label": "VIP 1 - 1 Year"},
    "vip1_life": {"tier": "vip1", "price": 20000, "days": None, "label": "VIP 1 - Lifetime"},
    "vip2_1m":   {"tier": "vip2", "price": 10000, "days": 30,   "label": "VIP 2 - 1 Month"},
    "vip2_2m":   {"tier": "vip2", "price": 12000, "days": 60,   "label": "VIP 2 - 2 Months"},
    "vip2_5m":   {"tier": "vip2", "price": 15000, "days": 150,  "label": "VIP 2 - 5 Months"},
    "vip2_1y":   {"tier": "vip2", "price": 18000, "days": 365,  "label": "VIP 2 - 1 Year"},
    "vip2_life": {"tier": "vip2", "price": 20000, "days": None, "label": "VIP 2 - Lifetime"},
    "both_life": {"tier": "both", "price": 40000, "days": None, "label": "VIP 1 + VIP 2 - Lifetime"},
}

# --------------------------------------------------------------------------
# Environment helpers (secrets are read here, never hard-coded)
# --------------------------------------------------------------------------


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def _env_int(name: str, default: int = 0) -> int:
    try:
        return int(_env(name) or default)
    except ValueError:
        return default


def owner_tg_id() -> int:
    return _env_int("OWNER_TG_ID", 0)


def split_minutes() -> int:
    return max(1, min(120, _env_int("SPLIT_MINUTES", 10)))


def telethon_enabled() -> bool:
    return _env("ENABLE_TELETHON") in {"1", "true", "True", "yes"}


def now_ms() -> int:
    return int(time.time() * 1000)


# --------------------------------------------------------------------------
# Firebase Admin initialisation (graceful degradation)
# --------------------------------------------------------------------------

_firebase_app: Any = None
_firebase_error: Optional[str] = None


def _ensure_firebase() -> bool:
    """Initialise Firebase Admin once. Returns True when ready.

    Credential sources, in order:
    1. FIREBASE_SERVICE_ACCOUNT_JSON - the service-account JSON itself
       (a base64-encoded JSON string is also accepted, which is handy on
       hosts whose env UI mangles multi-line values).
    2. GOOGLE_APPLICATION_CREDENTIALS - path to a service-account file.
    """
    global _firebase_app, _firebase_error
    if _firebase_app is not None:
        return True
    if firebase_admin is None or credentials is None:
        _firebase_error = "firebase_admin_not_installed"
        return False
    try:
        raw = _env("FIREBASE_SERVICE_ACCOUNT_JSON")
        if raw:
            if not raw.lstrip().startswith("{"):
                raw = base64.b64decode(raw).decode("utf-8")
            info = json.loads(raw)
            cred = credentials.Certificate(info)
        elif _env("GOOGLE_APPLICATION_CREDENTIALS"):
            cred = credentials.Certificate(_env("GOOGLE_APPLICATION_CREDENTIALS"))
        else:
            _firebase_error = "firebase_credentials_not_configured"
            return False
        try:
            _firebase_app = firebase_admin.get_app()
        except ValueError:
            _firebase_app = firebase_admin.initialize_app(cred)
        _firebase_error = None
        logger.info("Firebase Admin initialised")
        return True
    except Exception as exc:  # never log credential material
        _firebase_error = type(exc).__name__
        logger.error("Firebase Admin init failed: %s", type(exc).__name__)
        return False


def get_db() -> Any:
    if not _ensure_firebase():
        raise HTTPException(
            status_code=503,
            detail=(
                "Firestore is not configured on the server "
                f"({_firebase_error or 'unavailable'}). Set "
                "FIREBASE_SERVICE_ACCOUNT_JSON or "
                "GOOGLE_APPLICATION_CREDENTIALS."
            ),
        )
    return firestore.client(_firebase_app)


# Timestamps are stored as epoch milliseconds (createdAt/updatedAt/...)
# to match the frontend schema, which renders them with new Date(ms).


def _to_ms(value: Any) -> int:
    """Normalise a stored vip*Until value (ms int / seconds / Timestamp)."""
    if value is None:
        return 0
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        v = int(value)
        # Tolerate epoch-seconds values written by older clients.
        return v * 1000 if 0 < v < 10_000_000_000 else v
    if isinstance(value, datetime):
        return int(value.timestamp() * 1000)
    ts = getattr(value, "timestamp", None)
    if callable(ts):
        try:
            return int(ts() * 1000)
        except Exception:
            return 0
    return 0


# --------------------------------------------------------------------------
# VIP granting (shared by auto-approve and Telegram manual approve)
# --------------------------------------------------------------------------


def _vip_fields(plan: dict[str, Any], user_data: dict[str, Any], at_ms: int) -> dict[str, int]:
    fields: dict[str, int] = {}
    tiers = ("vip1", "vip2") if plan["tier"] == "both" else (plan["tier"],)
    for tier in tiers:
        key = f"{tier}Until"
        current = _to_ms(user_data.get(key))
        if plan["days"] is None:
            fields[key] = LIFETIME_UNTIL_MS
        elif current >= LIFETIME_UNTIL_MS:
            fields[key] = LIFETIME_UNTIL_MS  # already lifetime: never shorten
        else:
            base = max(at_ms, current)  # extend from max(now, current expiry)
            fields[key] = base + int(plan["days"]) * DAY_MS
    return fields


def approve_order_transaction(
    db: Any,
    order_id: str,
    *,
    tx_id: Optional[str],
    receipt_amount: Optional[int],
    require_payment_match: bool,
    approved_via: str,
) -> dict[str, Any]:
    """Atomically consume the payment log, grant VIP and approve the order.

    With require_payment_match=True (auto-approve) the payment log must
    exist, be unused and cover the price, re-checked inside the
    transaction so a txId can never be spent twice. With False (owner
    manual approve) a matching unused log is still consumed if present.
    """
    transaction = db.transaction()

    @firestore.transactional
    def _txn(txn: Any) -> dict[str, Any]:
        order_ref = db.collection("orders").document(order_id)
        order_snap = txn.get(order_ref)
        if not order_snap.exists:
            return {"result": "not_found"}
        order = order_snap.to_dict() or {}
        if order.get("status") == "approved":
            return {"result": "already_approved", "order": order}
        if order.get("status") == "rejected":
            return {"result": "already_rejected", "order": order}

        plan = PLANS.get(str(order.get("plan") or ""))
        if plan is None:
            return {"result": "invalid_plan", "order": order}
        price = int(plan["price"])
        effective_tx = tx_id or (str(order["txId"]) if order.get("txId") else None)

        payment_ref = None
        payment_amount: Optional[int] = None
        if effective_tx:
            payment_ref = db.collection("payment_logs").document(effective_tx)
            pay_snap = txn.get(payment_ref)
            if pay_snap.exists:
                payment = pay_snap.to_dict() or {}
                payment_amount = _to_amount(payment.get("amount"))
                if payment.get("used"):
                    if require_payment_match:
                        return {"result": "payment_used", "order": order}
                    payment_ref = None  # manual override: don't re-consume
                elif require_payment_match and (
                    payment_amount is None or payment_amount < price
                ):
                    return {"result": "payment_underpaid", "order": order}
            elif require_payment_match:
                return {"result": "payment_not_found", "order": order}
            else:
                payment_ref = None
        elif require_payment_match:
            return {"result": "payment_not_found", "order": order}

        if require_payment_match and (receipt_amount is None or receipt_amount < price):
            return {"result": "receipt_underpaid", "order": order}

        uid = str(order.get("uid") or "")
        if not uid:
            return {"result": "invalid_order", "order": order}
        user_ref = db.collection("users").document(uid)
        user_snap = txn.get(user_ref)
        user_data = (user_snap.to_dict() or {}) if user_snap.exists else {}

        at = now_ms()
        vip = _vip_fields(plan, user_data, at)
        user_update: dict[str, Any] = {
            **vip,
            "updatedAt": now_ms(),
            "updatedAtMs": at,
        }
        if order.get("username"):
            user_update["username"] = order["username"]
        txn.set(user_ref, user_update, merge=True)

        if payment_ref is not None:
            txn.update(
                payment_ref,
                {
                    "used": True,
                    "usedBy": uid,
                    "usedForOrder": order_id,
                    "usedAt": now_ms(),
                    "usedAtMs": at,
                },
            )

        txn.update(
            order_ref,
            {
                "status": "approved",
                "txId": effective_tx,
                "receiptAmount": receipt_amount,
                "paymentAmount": payment_amount,
                "approvedVia": approved_via,
                "approvedAt": now_ms(),
                "approvedAtMs": at,
                "updatedAt": now_ms(),
                "updatedAtMs": at,
                **vip,
            },
        )
        return {"result": "approved", "order": order, "vip": vip}

    return _txn(transaction)


def reject_order_transaction(db: Any, order_id: str) -> dict[str, Any]:
    transaction = db.transaction()

    @firestore.transactional
    def _txn(txn: Any) -> dict[str, Any]:
        ref = db.collection("orders").document(order_id)
        snap = txn.get(ref)
        if not snap.exists:
            return {"result": "not_found"}
        order = snap.to_dict() or {}
        if order.get("status") in {"approved", "rejected"}:
            return {"result": f"already_{order['status']}", "order": order}
        at = now_ms()
        txn.update(
            ref,
            {
                "status": "rejected",
                "rejectedVia": "telegram_owner",
                "rejectedAt": now_ms(),
                "rejectedAtMs": at,
                "updatedAt": now_ms(),
                "updatedAtMs": at,
            },
        )
        return {"result": "rejected", "order": order}

    return _txn(transaction)


# --------------------------------------------------------------------------
# Parsing helpers for KPay / Wave notifications and receipts
# --------------------------------------------------------------------------


def normalize_tx_id(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip().replace(" ", "").replace("-", "")
    text = re.sub(r"[^A-Za-z0-9]", "", text)
    if not text:
        return None
    # Preserve all-digit ids exactly (leading zeros matter); upper-case
    # alphanumeric ids so receipt/log matching is case-insensitive.
    return text if text.isdigit() else text.upper()


def _to_amount(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    digits = re.sub(r"[^\d]", "", str(value))
    return int(digits) if digits else None


_TX_LABEL_RE = re.compile(
    r"(?:transaction\s*(?:id|no\.?|number)?|tx\s*id|reference\s*(?:id|no\.?)?"
    r"|ref\s*(?:id|no\.?)?|receipt\s*(?:id|no\.?)?)\s*[:#\-]?\s*"
    r"([A-Za-z0-9][A-Za-z0-9\-]{7,})",
    re.IGNORECASE,
)
_TX_LONG_DIGITS_RE = re.compile(r"\b\d{12,}\b")
_TX_ALNUM_RE = re.compile(r"\b(?=[A-Za-z0-9]*\d)[A-Za-z0-9]{12,}\b")


def parse_tx_id(text: str) -> Optional[str]:
    match = _TX_LABEL_RE.search(text or "")
    if match:
        return normalize_tx_id(match.group(1))
    digits = _TX_LONG_DIGITS_RE.findall(text or "")
    if digits:
        return normalize_tx_id(max(digits, key=len))
    alnum = _TX_ALNUM_RE.findall(text or "")
    if alnum:
        return normalize_tx_id(max(alnum, key=len))
    return None


_AMOUNT_LABEL_RE = re.compile(
    r"(?:received|amount|transferred|payment|paid|credit(?:ed)?|"
    r"လက်ခံ(?:ရရှိ)?|ပမာဏ|ငွေလွှဲ)[^\d]{0,30}?([\d][\d,]*)",
    re.IGNORECASE,
)
_AMOUNT_CURRENCY_RE = re.compile(
    r"([\d][\d,]*)\s*(?:Ks|Kyat|MMK|ကျပ်)\b", re.IGNORECASE
)
_AMOUNT_PREFIX_RE = re.compile(r"(?:Ks|Kyat|MMK)\s*([\d][\d,]*)", re.IGNORECASE)
_BALANCE_HINT_RE = re.compile(r"balance|လက်ကျန်", re.IGNORECASE)


def _plausible_amount(raw: str) -> Optional[int]:
    amount = _to_amount(raw)
    if amount is None or amount < 100 or amount > 100_000_000:
        return None
    return amount


def parse_amount(text: str, tx_id: Optional[str] = None) -> Optional[int]:
    cleaned = text or ""
    if tx_id:
        cleaned = cleaned.replace(tx_id, " ")
    # Drop any remaining long digit runs (tx ids / phone numbers) so they
    # can never be mistaken for an amount.
    cleaned = _TX_LONG_DIGITS_RE.sub(" ", cleaned)

    match = _AMOUNT_LABEL_RE.search(cleaned)
    if match:
        amount = _plausible_amount(match.group(1))
        if amount is not None:
            return amount

    for match in _AMOUNT_CURRENCY_RE.finditer(cleaned):
        # Skip "balance 50,000 Ks" style figures: the received amount is
        # what matters, not the remaining balance.
        context = cleaned[max(0, match.start() - 30):match.start()]
        if _BALANCE_HINT_RE.search(context):
            continue
        amount = _plausible_amount(match.group(1))
        if amount is not None:
            return amount

    match = _AMOUNT_PREFIX_RE.search(cleaned)
    if match:
        return _plausible_amount(match.group(1))
    return None


def infer_method(text: str, provided: Optional[str]) -> str:
    if provided and provided.strip():
        return provided.strip()[:32]
    lowered = (text or "").lower()
    if "wave" in lowered:
        return "Wave"
    if "kpay" in lowered or "kbz" in lowered:
        return "KPay"
    return "unknown"


# --------------------------------------------------------------------------
# Telegram Bot API helpers (best-effort: never fail an order because of it)
# --------------------------------------------------------------------------


def _bot_api(method: str, **kwargs: Any) -> Optional[dict[str, Any]]:
    token = _env("TELEGRAM_BOT_TOKEN")
    if not token:
        logger.warning("TELEGRAM_BOT_TOKEN not configured; skipping %s", method)
        return None
    try:
        with httpx.Client(timeout=30) as client:
            resp = client.post(
                f"https://api.telegram.org/bot{token}/{method}", **kwargs
            )
        data = resp.json()
        if not data.get("ok"):
            logger.error("Telegram %s failed: %s", method, data.get("description"))
            return None
        return data
    except Exception as exc:
        logger.error("Telegram %s error: %s", method, type(exc).__name__)
        return None


def tg_send_message(chat_id: int, text: str) -> bool:
    return _bot_api(
        "sendMessage",
        json={"chat_id": chat_id, "text": text[:4096]},
    ) is not None


def tg_send_order_photo(
    order_id: str, caption: str, image_bytes: bytes, mime: str
) -> bool:
    chat_id = owner_tg_id()
    if not chat_id:
        logger.warning("OWNER_TG_ID not configured; cannot notify owner")
        return False
    keyboard = {
        "inline_keyboard": [[
            {"text": "✅ Approve", "callback_data": f"approve:{order_id}"},
            {"text": "❌ Reject", "callback_data": f"reject:{order_id}"},
        ]]
    }
    ext = {"image/png": "png", "image/webp": "webp"}.get(mime, "jpg")
    return _bot_api(
        "sendPhoto",
        data={
            "chat_id": str(chat_id),
            "caption": caption[:1024],
            "reply_markup": json.dumps(keyboard),
        },
        files={"photo": (f"receipt-{order_id}.{ext}", image_bytes, mime)},
    ) is not None


def tg_answer_callback(callback_id: str, text: str) -> None:
    _bot_api(
        "answerCallbackQuery",
        json={"callback_query_id": callback_id, "text": text[:200]},
    )


def tg_edit_message(chat_id: int, message_id: int, new_text: str, is_caption: bool) -> None:
    method = "editMessageCaption" if is_caption else "editMessageText"
    field = "caption" if is_caption else "text"
    limit = 1024 if is_caption else 4096
    _bot_api(
        method,
        json={
            "chat_id": chat_id,
            "message_id": message_id,
            field: new_text[:limit],
            "reply_markup": {"inline_keyboard": []},
        },
    )


# --------------------------------------------------------------------------
# Gemini receipt extraction
# --------------------------------------------------------------------------

_GEMINI_PROMPT = (
    "This image is a Myanmar mobile-money payment receipt (KBZPay/KPay or "
    "Wave Money). Extract the transaction ID and the transferred amount in "
    "MMK. Reply with ONLY a JSON object, no markdown, in exactly this "
    'shape: {"txId": "<transaction id as a string, or null>", '
    '"amount": <amount as an integer number of kyat, or null>}. '
    "Copy the transaction ID character for character, including leading "
    "zeros. The amount is the transferred/received amount, not the "
    "remaining balance."
)


def gemini_extract_receipt(image_bytes: bytes, mime: str) -> dict[str, Any]:
    """Returns {txId, amount, error}. Never raises."""
    api_key = _env("GEMINI_API_KEY")
    if not api_key:
        return {"txId": None, "amount": None, "error": "gemini_not_configured"}
    payload = {
        "contents": [{
            "parts": [
                {"text": _GEMINI_PROMPT},
                {"inline_data": {
                    "mime_type": mime,
                    "data": base64.b64encode(image_bytes).decode("ascii"),
                }},
            ]
        }],
        "generationConfig": {
            "temperature": 0,
            "responseMimeType": "application/json",
        },
    }
    try:
        with httpx.Client(timeout=60) as client:
            resp = client.post(
                GEMINI_URL,
                json=payload,
                headers={"x-goog-api-key": api_key},
            )
        if resp.status_code != 200:
            logger.error("Gemini HTTP %s", resp.status_code)
            return {"txId": None, "amount": None,
                    "error": f"gemini_http_{resp.status_code}"}
        data = resp.json()
        parts = (
            data.get("candidates", [{}])[0]
            .get("content", {})
            .get("parts", [])
        )
        text = "".join(p.get("text", "") for p in parts).strip()
        text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.MULTILINE).strip()
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", text, re.DOTALL)
            if not match:
                return {"txId": None, "amount": None, "error": "gemini_unparseable"}
            parsed = json.loads(match.group(0))
        return {
            "txId": normalize_tx_id(parsed.get("txId")),
            "amount": _to_amount(parsed.get("amount")),
            "error": None,
        }
    except Exception as exc:
        logger.error("Gemini extraction error: %s", type(exc).__name__)
        return {"txId": None, "amount": None,
                "error": f"gemini_{type(exc).__name__}"}


# --------------------------------------------------------------------------
# Request models / validation
# --------------------------------------------------------------------------


class PaymentWebhookIn(BaseModel):
    text: str = Field(default="", max_length=4000)
    method: Optional[str] = Field(default=None, max_length=32)
    amount: Optional[Any] = None
    txId: Optional[Any] = None


class VerifyOrderIn(BaseModel):
    uid: str = Field(min_length=1, max_length=128)
    username: str = Field(default="", max_length=64)
    plan: str = Field(min_length=1, max_length=32)
    method: str = Field(min_length=1, max_length=32)
    senderName: str = Field(min_length=1, max_length=128)
    receiptBase64: str = Field(min_length=1)
    orderId: Optional[str] = Field(default=None, max_length=128)

    @field_validator("uid")
    @classmethod
    def _uid_shape(cls, v: str) -> str:
        v = v.strip()
        if not re.fullmatch(r"[A-Za-z0-9_\-]+", v):
            raise ValueError("invalid uid")
        return v

    @field_validator("username", "method", "senderName", "plan")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()



class UploadInitIn(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    size: int = Field(gt=0)
    partMinutes: int = Field(default=10, ge=1, le=120)
    title: str = Field(default="", max_length=200)
    durationSec: float = Field(default=0, ge=0, le=86400)  # probed on phone; skips ffprobe
    smooth720: bool = False  # re-encode 720p CRF28: slower split, smoother playback

    @field_validator("filename", "title")
    @classmethod
    def _strip_upload(cls, v: str) -> str:
        return v.strip()


class UploadFinishIn(BaseModel):
    uploadId: str = Field(min_length=8, max_length=64)


def decode_receipt(raw: str) -> tuple[bytes, str]:
    """Validate + decode a base64 receipt image. Returns (bytes, mime)."""
    text = raw.strip()
    if text.startswith("data:"):
        header, _, text = text.partition(",")
        if ";base64" not in header:
            raise HTTPException(422, "receiptBase64 must be base64 image data")
    text = re.sub(r"\s+", "", text)
    # Reject before decoding if the payload cannot fit the ~8 MB limit.
    if len(text) > (MAX_RECEIPT_BYTES * 4 // 3) + 1024:
        raise HTTPException(413, "Receipt image too large (max ~8 MB)")
    try:
        data = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(422, "receiptBase64 is not valid base64")
    if not data:
        raise HTTPException(422, "Receipt image is empty")
    if len(data) > MAX_RECEIPT_BYTES:
        raise HTTPException(413, "Receipt image too large (max ~8 MB)")
    if data.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        mime = "image/webp"
    else:
        raise HTTPException(422, "Receipt must be a JPEG, PNG or WebP image")
    return data, mime


# --------------------------------------------------------------------------
# App, CORS, rate limiting, body-size guard
# --------------------------------------------------------------------------


def _register_telegram_webhook() -> None:
    """Point the bot webhook at this service (idempotent, best-effort)."""
    if not _env("TELEGRAM_BOT_TOKEN"):
        return
    base = _env("PUBLIC_BASE_URL") or "https://aks-stream-api.onrender.com"
    payload: dict[str, Any] = {"url": base.rstrip("/") + "/api/telegram-webhook"}
    if _env("WEBHOOK_SECRET"):
        payload["secret_token"] = _env("WEBHOOK_SECRET")
    if _bot_api("setWebhook", json=payload):
        logger.info("Telegram webhook registered")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _ensure_firebase()
    _register_telegram_webhook()
    task: Optional[asyncio.Task] = None
    if telethon_enabled():
        task = asyncio.create_task(run_telethon_worker())
        logger.info("Telethon worker task started")
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass


app = FastAPI(title="AKS STREAM API", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

_RATE_BUCKETS: dict[tuple[str, str], deque] = defaultdict(deque)
_RATE_LIMITS = {  # (bucket, max requests per 60s per IP)
    "/api/verify-order": 20,
    "/api/payment-webhook": 120,
    "/api/telegram-webhook": 120,
    "/api/split-status": 120,
    "/api/upload-init": 10,
    "/api/upload-chunk": 900,
    "/api/upload-finish": 10,
    "/api/upload-status": 300,
}
_RATE_DEFAULT = 300


@app.middleware("http")
async def guard_middleware(request: Request, call_next: Any) -> Any:
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > MAX_BODY_BYTES:
        return JSONResponse(
            status_code=413, content={"detail": "Request body too large"}
        )
    forwarded = request.headers.get("x-forwarded-for", "")
    ip = forwarded.split(",")[0].strip() if forwarded else (
        request.client.host if request.client else "unknown"
    )
    limit = _RATE_LIMITS.get(request.url.path, _RATE_DEFAULT)
    bucket = _RATE_BUCKETS[(ip, request.url.path)]
    cutoff = time.monotonic() - 60
    while bucket and bucket[0] < cutoff:
        bucket.popleft()
    if len(bucket) >= limit:
        return JSONResponse(
            status_code=429, content={"detail": "Too many requests"}
        )
    bucket.append(time.monotonic())
    return await call_next(request)


@app.exception_handler(Exception)
async def unhandled_exception_handler(_request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled error: %s", type(exc).__name__)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


# --------------------------------------------------------------------------
# Endpoints
# --------------------------------------------------------------------------


@app.get("/")
def root() -> dict[str, Any]:
    return {"service": "AKS STREAM API", "health": "/health"}


@app.get("/health")
def health() -> dict[str, Any]:
    firebase_ready = _ensure_firebase()
    return {
        "status": "ok" if firebase_ready else "degraded",
        "service": "AKS STREAM API",
        "timeMs": now_ms(),
        "config": {
            "firebaseReady": firebase_ready,
            "firebaseError": _firebase_error,
            "geminiConfigured": bool(_env("GEMINI_API_KEY")),
            "telegramBotConfigured": bool(_env("TELEGRAM_BOT_TOKEN")),
            "webhookSecretConfigured": bool(_env("WEBHOOK_SECRET")),
            "ownerTelegramConfigured": bool(owner_tg_id()),
            "telethonEnabled": telethon_enabled(),
            "telethonConfigured": bool(
                _env("TELEGRAM_API_ID")
                and _env("TELEGRAM_API_HASH")
                and _env("TELEGRAM_BOT_TOKEN")
            ),
            "splitMinutes": split_minutes(),
        },
    }


@app.post("/api/payment-webhook")
def payment_webhook(
    body: PaymentWebhookIn,
    x_webhook_secret: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    """MacroDroid forwards KPay/Wave notification text here.

    Authenticated with the shared X-Webhook-Secret header. Stores an
    idempotent payment_logs/{txId} document (an existing log is never
    reset, so a replayed notification cannot resurrect a spent txId).
    """
    secret = _env("WEBHOOK_SECRET")
    if not secret:
        raise HTTPException(503, "WEBHOOK_SECRET is not configured on the server")
    if not x_webhook_secret or not hmac.compare_digest(x_webhook_secret, secret):
        raise HTTPException(401, "Invalid webhook secret")

    text = body.text or ""
    tx_id = normalize_tx_id(body.txId) or parse_tx_id(text)
    amount = _to_amount(body.amount)
    if amount is None:
        amount = parse_amount(text, tx_id)
    method = infer_method(text, body.method)

    if not tx_id:
        # No recognisable transaction id: keep the log under a stable
        # content hash so the owner can still reconcile it manually,
        # and replays stay idempotent.
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]
        tx_id = f"NOID{digest}".upper()
        logger.warning("Payment webhook without parseable txId; stored as %s", tx_id)

    db = get_db()
    ref = db.collection("payment_logs").document(tx_id)
    doc = {
        "txId": tx_id,
        "amount": amount,
        "method": method,
        "raw": text[:4000],
        "used": False,
        "createdAt": now_ms(),
        "createdAtMs": now_ms(),
    }
    try:
        ref.create(doc)  # atomic: fails if the document already exists
        created = True
    except Exception as exc:
        if type(exc).__name__ in {"AlreadyExists", "Conflict"}:
            created = False
        else:
            raise HTTPException(503, f"Firestore write failed ({type(exc).__name__})")
    logger.info(
        "payment-webhook txId=%s amount=%s method=%s created=%s",
        tx_id, amount, method, created,
    )
    return {
        "ok": True,
        "txId": tx_id,
        "amount": amount,
        "method": method,
        "created": created,
        "duplicate": not created,
    }


@app.post("/api/verify-order")
def verify_order(body: VerifyOrderIn) -> dict[str, Any]:
    """Create a pending order, try strict auto-approval, else ask owner."""
    plan = PLANS.get(body.plan)
    if plan is None:
        raise HTTPException(
            422,
            f"Unknown plan '{body.plan}'. Valid plans: {', '.join(sorted(PLANS))}",
        )
    price = int(plan["price"])
    image_bytes, mime = decode_receipt(body.receiptBase64)
    db = get_db()

    at = now_ms()
    # Frontend creates the pending order first (so it is never lost if
    # this backend was asleep); reuse that doc instead of duplicating.
    if body.orderId and re.fullmatch(r"[A-Za-z0-9_\-]+", body.orderId):
        order_ref = db.collection("orders").document(body.orderId)
        order_id = body.orderId
    else:
        order_ref = db.collection("orders").document()
        order_id = order_ref.id
    order_doc = {
        "uid": body.uid,
        "username": body.username,
        "plan": body.plan,
        "planLabel": plan["label"],
        "price": price,
        "method": body.method,
        "senderName": body.senderName,
        "status": "pending",
        "txId": None,
        "receiptAmount": None,
        "receiptMime": mime,
        "receiptBytes": len(image_bytes),
        "createdAt": now_ms(),
        "createdAtMs": at,
        "updatedAt": now_ms(),
        "updatedAtMs": at,
    }
    try:
        order_ref.set(order_doc, merge=True)
    except Exception as exc:
        raise HTTPException(503, f"Firestore write failed ({type(exc).__name__})")

    extracted = gemini_extract_receipt(image_bytes, mime)
    tx_id, receipt_amount = extracted["txId"], extracted["amount"]
    pending_reason = extracted["error"] or "no_matching_payment"

    if tx_id and receipt_amount is not None and receipt_amount >= price:
        outcome = approve_order_transaction(
            db,
            order_id,
            tx_id=tx_id,
            receipt_amount=receipt_amount,
            require_payment_match=True,
            approved_via="auto",
        )
        if outcome["result"] == "approved":
            logger.info("Order %s auto-approved (txId=%s)", order_id, tx_id)
            if owner_tg_id():
                tg_send_message(
                    owner_tg_id(),
                    "✅ AKS STREAM auto-approved\n"
                    f"User: {body.username} ({body.uid})\n"
                    f"Plan: {plan['label']} ({price:,} MMK)\n"
                    f"Method: {body.method} | Sender: {body.senderName}\n"
                    f"TxID: {tx_id} | Receipt: {receipt_amount:,} MMK\n"
                    f"Order: {order_id}",
                )
            return {
                "status": "approved",
                "message": "🎉 VIP Unlock ပြီးပါပြီ!",
                "orderId": order_id,
                "plan": body.plan,
                "price": price,
                **outcome.get("vip", {}),
            }
        pending_reason = outcome["result"]
    elif tx_id and receipt_amount is not None and receipt_amount < price:
        pending_reason = "receipt_underpaid"
    elif not extracted["error"] and not tx_id:
        pending_reason = "no_tx_id_on_receipt"

    # Pending path: record what Gemini saw, then ask the owner in
    # Telegram with the receipt photo + Approve/Reject buttons. A
    # Gemini failure lands here too - the order is never lost.
    try:
        order_ref.update({
            "txId": tx_id,
            "receiptAmount": receipt_amount,
            "pendingReason": pending_reason,
            "updatedAt": now_ms(),
            "updatedAtMs": now_ms(),
        })
    except Exception as exc:
        logger.error("Order %s pending update failed: %s",
                     order_id, type(exc).__name__)

    caption = (
        "🧾 AKS STREAM payment to review\n"
        f"User: {body.username}\n"
        f"UID: {body.uid}\n"
        f"Plan: {plan['label']} ({body.plan})\n"
        f"Price: {price:,} MMK\n"
        f"Method: {body.method} | Sender: {body.senderName}\n"
        f"Receipt TxID: {tx_id or 'not detected'}\n"
        f"Receipt amount: "
        f"{f'{receipt_amount:,} MMK' if receipt_amount is not None else 'not detected'}\n"
        f"Reason pending: {pending_reason}\n"
        f"Order: {order_id}"
    )
    notified = tg_send_order_photo(order_id, caption, image_bytes, mime)
    if not notified and owner_tg_id():
        # Photo failed (or bot issue): plain message so owner still knows.
        notified = tg_send_message(
            owner_tg_id(), caption + "\n(Receipt photo ပို့မရပါ — App Owner Panel > Orders မှာ ကြည့်ပါ)")
    logger.info("Order %s pending (%s), owner notified=%s",
                order_id, pending_reason, notified)
    return {
        "status": "pending",
        "message": "⏳ ပြေစာ ရပြီ — Owner စစ်ပြီးမှ VIP Unlock ဖြစ်မယ်",
        "orderId": order_id,
        "plan": body.plan,
        "price": price,
        "reason": pending_reason,
        "telegramNotified": notified,
    }


@app.post("/api/telegram-webhook")
async def telegram_webhook(request: Request) -> dict[str, Any]:
    """Telegram Bot API webhook: owner Approve/Reject + /start.

    Note: when registering the webhook, pass secret_token=WEBHOOK_SECRET
    (see .env.example). If Telegram sends the secret header it is
    verified here; callback actions additionally require the sender to
    be OWNER_TG_ID, which is the authoritative check.
    """
    secret = _env("WEBHOOK_SECRET")
    header_secret = request.headers.get("x-telegram-bot-api-secret-token")
    if secret and header_secret and not hmac.compare_digest(header_secret, secret):
        raise HTTPException(401, "Invalid telegram webhook secret")
    try:
        update = await request.json()
    except Exception:
        raise HTTPException(422, "Invalid JSON body")
    if not isinstance(update, dict):
        raise HTTPException(422, "Invalid update")

    callback = update.get("callback_query")
    if isinstance(callback, dict):
        return _handle_callback(callback)

    message = update.get("message")
    if isinstance(message, dict):
        _handle_message(message)
    return {"ok": True}


def _handle_message(message: dict[str, Any]) -> None:
    text = str(message.get("text") or "").strip()
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    sender = message.get("from") or {}
    if not isinstance(chat_id, int) or not text:
        return
    command = text.split()[0].split("@")[0].lower()
    if command in {"/start", "/help"}:
        if sender.get("id") == owner_tg_id() and owner_tg_id():
            reply = (
                "👑 AKS STREAM owner bot ready.\n"
                "Payment orders needing review will arrive here with "
                "Approve / Reject buttons.\n"
                "Forward a poster + video here to split it and create a "
                "series draft (Telethon worker must be enabled)."
            )
        else:
            reply = (
                "🎬 Welcome to AKS STREAM.\n"
                "Buy VIP inside the app; if your payment needs manual "
                "review, the owner will approve it from here."
            )
        tg_send_message(chat_id, reply)
    elif command == "/id":
        tg_send_message(
            chat_id,
            f"Your Telegram ID: {sender.get('id')}\nChat ID: {chat_id}",
        )


def _handle_callback(callback: dict[str, Any]) -> dict[str, Any]:
    callback_id = str(callback.get("id") or "")
    data = str(callback.get("data") or "")
    sender = callback.get("from") or {}
    message = callback.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    message_id = message.get("message_id")
    original = message.get("caption") or message.get("text") or ""
    is_caption = bool(message.get("caption"))

    if not owner_tg_id() or sender.get("id") != owner_tg_id():
        if callback_id:
            tg_answer_callback(callback_id, "⛔ Only the owner can do this.")
        logger.warning("Rejected callback from non-owner id=%s", sender.get("id"))
        return {"ok": True}

    action, _, order_id = data.partition(":")
    if action not in {"approve", "reject"} or not order_id:
        if callback_id:
            tg_answer_callback(callback_id, "Unknown action.")
        return {"ok": True}

    db = get_db()
    if action == "approve":
        outcome = approve_order_transaction(
            db,
            order_id,
            tx_id=None,
            receipt_amount=None,
            require_payment_match=False,
            approved_via="telegram_owner",
        )
    else:
        outcome = reject_order_transaction(db, order_id)
    result = outcome["result"]
    order = outcome.get("order") or {}

    labels = {
        "approved": "✅ Approved - VIP granted",
        "rejected": "❌ Rejected",
        "already_approved": "ℹ️ Already approved earlier",
        "already_rejected": "ℹ️ Already rejected earlier",
        "not_found": "⚠️ Order not found",
    }
    label = labels.get(result, f"⚠️ {result}")
    if callback_id:
        tg_answer_callback(callback_id, label)
    if isinstance(chat_id, int) and isinstance(message_id, int):
        suffix = f"\n\n{label}"
        if order.get("username"):
            suffix += f"\nUser: {order['username']} | Plan: {order.get('plan')}"
        tg_edit_message(chat_id, message_id, original + suffix, is_caption)
    logger.info("Telegram callback %s order=%s result=%s", action, order_id, result)
    return {"ok": True, "result": result}


# --------------------------------------------------------------------------
# Device-upload video splitter (owner only): phone chunks -> FFmpeg parts
# --------------------------------------------------------------------------
# Flow: POST /api/upload-init -> POST /api/upload-chunk?uploadId&index
# (8MB chunks, adaptive-parallel + out-of-order OK, idempotent) ->
# POST /api/upload-finish assembles in order and starts the split job;
# GET /api/split-status?jobId=... reports {stage, percent, message,
# results}. Source is split with FFmpeg stream-copy (-c copy, no
# re-encode); each part <=200MB is uploaded to Catbox (free, anonymous)
# 3-at-a-time in parallel and its direct URL returned. Parts >200MB
# come back as error entries (use smaller partMinutes).
# LIMITS: Render free tier disk/RAM is small and ephemeral; a 3GB file
# needs ~2x its size free on disk at peak (source + parts). Upload
# speed ceiling is the phone's internet upload speed.

MAX_SPLIT_BYTES = int(3.5 * 1024 * 1024 * 1024)   # 3.5GB source ceiling
PART_MAX_BYTES = 512 * 1024 * 1024                 # largest host limit (0x0.st)
MAX_SPLIT_PARTS = 200
CATBOX_API = "https://catbox.moe/user/api.php"
_BROWSER_UA = ("Mozilla/5.0 (Linux; Android 14; Redmi) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/126.0 Mobile Safari/537.36")

_split_lock = threading.Lock()
_split_state: dict[str, Any] = {
    "jobId": None, "busy": False, "stage": "idle", "percent": 0,
    "message": "အလုပ်မရှိသေးပါ", "results": [], "error": None,
    "startedAt": None, "finishedAt": None,
}


def _split_update(**kw: Any) -> None:
    with _split_lock:
        _split_state.update(kw)


def _require_owner(authorization: Optional[str]) -> None:
    """Owner-only gate: Firebase ID token whose uid == OWNER_UID."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Owner Login လိုအပ်ပါတယ် (Authorization Bearer token မပါပါ)")
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise HTTPException(401, "Owner Login လိုအပ်ပါတယ်")
    if not _ensure_firebase() or fb_auth is None:
        raise HTTPException(503, "Firebase မချိတ်ရသေးပါ — Server config စစ်ပါ")
    try:
        decoded = fb_auth.verify_id_token(token, app=_firebase_app)
    except Exception:
        raise HTTPException(401, "Login သက်တမ်းကုန်သွားပါပြီ — ပြန် Login ဝင်ပါ")
    if decoded.get("uid") != OWNER_UID:
        raise HTTPException(403, "Owner အကောင့်သာ အသုံးပြုနိုင်ပါတယ်")



def _host_post(url: str, data: dict, field: str, path: Path) -> httpx.Response:
    with path.open("rb") as fh:
        return httpx.post(
            url, data=data,
            files={field: (path.name, fh, "video/mp4")},
            headers={"User-Agent": _BROWSER_UA},
            timeout=httpx.Timeout(1800.0, connect=30.0),
            follow_redirects=True,
        )


def _try_0x0(path: Path) -> str:
    resp = _host_post("https://0x0.st", {}, "file", path)
    text = resp.text.strip()
    if resp.status_code == 200 and text.startswith("http"):
        return text
    raise RuntimeError(f"0x0 HTTP {resp.status_code}: {text[:80]}")


def _try_pomf(path: Path) -> str:
    resp = _host_post("https://pomf.lain.la/upload.php", {}, "files[]", path)
    if resp.status_code == 200:
        files = (resp.json() or {}).get("files") or []
        if files and str(files[0].get("url", "")).startswith("http"):
            return files[0]["url"]
    raise RuntimeError(f"Pomf HTTP {resp.status_code}: {resp.text[:80]}")


def _try_tmpfiles(path: Path) -> str:
    if path.stat().st_size > 100 * 1024 * 1024:
        raise RuntimeError("Tmpfiles 100MB limit")
    resp = _host_post("https://tmpfiles.org/api/v1/upload", {}, "file", path)
    url = ((resp.json() or {}).get("data") or {}).get("url", "")
    if resp.status_code == 200 and url.startswith("http"):
        # page URL -> direct download URL (playable)
        return url.replace("tmpfiles.org/", "tmpfiles.org/dl/", 1)
    raise RuntimeError(f"Tmpfiles HTTP {resp.status_code}: {resp.text[:80]}")


def _try_litterbox(path: Path) -> str:
    resp = _host_post(
        "https://litterbox.catbox.moe/resources/internals/api.php",
        {"reqtype": "fileupload", "time": "72h"}, "fileToUpload", path)
    text = resp.text.strip()
    if resp.status_code == 200 and text.startswith("http"):
        return text
    raise RuntimeError(f"Litterbox HTTP {resp.status_code}: {text[:80]}")


def _try_catbox(path: Path) -> str:
    resp = _host_post(CATBOX_API, {"reqtype": "fileupload"},
                      "fileToUpload", path)
    text = resp.text.strip()
    if resp.status_code == 200 and text.startswith("http"):
        return text
    raise RuntimeError(f"Catbox HTTP {resp.status_code}: {text[:80]}")


# (name, fn, temporary?) — tested 2026-12-28: 0x0 uploads disabled,
# Pomf OK direct URL, Tmpfiles OK (100MB), Litterbox empty reply,
# Catbox OK from VM but 412 from Render IP, Gofile no direct URL (skipped).
_PART_HOSTS = [
    ("pomf", _try_pomf, False),
    ("0x0", _try_0x0, False),
    ("tmpfiles", _try_tmpfiles, True),
    ("litterbox", _try_litterbox, True),
    ("catbox", _try_catbox, False),
]


def _hosts_for_size(size: int) -> list:
    """Fastest-likely host first for this part size. Pomf streams direct
    and takes big parts; Tmpfiles is only usable <=100MB and temporary,
    so for big parts permanent hosts come before temporary ones."""
    by_name = {name: (name, fn, tmp) for name, fn, tmp in _PART_HOSTS}
    if size > 100 * 1024 * 1024:
        order = ["pomf", "catbox", "0x0", "litterbox"]
    else:
        order = ["pomf", "tmpfiles", "catbox", "0x0", "litterbox"]
    return [by_name[n] for n in order]


def _upload_part(path: Path) -> tuple[str, str, bool]:
    """Try hosts in order; returns (url, host, temporary) or raises
    RuntimeError listing every host failure."""
    errors = []
    for name, fn, temporary in _hosts_for_size(path.stat().st_size):
        try:
            url = fn(path)
            logger.info("Part %s uploaded via %s (temporary=%s)",
                        path.name, name, temporary)
            return url, name, temporary
        except Exception as exc:
            errors.append(f"{name}: {exc}")
            logger.warning("Part %s host %s failed: %s", path.name, name, exc)
    raise RuntimeError(" | ".join(errors)[:400])


def _split_and_upload(source: Path, workdir: Path, part_minutes: int,
                      title: str, results: list[dict[str, Any]],
                      duration_hint: float = 0,
                      smooth720: bool = False) -> None:
    """(Probe) -> single-pass FFmpeg segment split -> host upload.
    Appends to results. Deletes source after splitting to free disk.
    Raises on hard failure. duration_hint (from phone) skips ffprobe."""
    # 2) Duration: trust phone probe, ffprobe only as fallback -------
    duration = float(duration_hint or 0)
    if duration <= 0:
        _split_update(stage="probing", percent=52, message="Video ကြာချိန် စစ်နေတယ်…")
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(source)],
            capture_output=True, text=True, timeout=180,
        )
        try:
            duration = float(probe.stdout.strip())
        except ValueError:
            raise RuntimeError("Video file ကို ဖတ်မရပါ — MP4 file ဟုတ်မဟုတ် စစ်ပါ")
    if duration <= 0:
        raise RuntimeError("Video ကြာချိန် မတွေ့ပါ")
    expected = math.ceil(duration / (part_minutes * 60))
    if expected > MAX_SPLIT_PARTS:
        raise RuntimeError(
            f"အပိုင်း {expected} ပိုင်း ဖြစ်သွားမယ် (အများဆုံး {MAX_SPLIT_PARTS}) — "
            "တစ်ပိုင်းမိနစ် ပိုကြီးတာ ရွေးပါ"
        )

    # 3) Single-pass FFmpeg segment split ----------------------------
    # Fragmented MP4 (empty_moov first) so playback starts instantly
    # without waiting for a moov atom at the end of the file — this is
    # the main anti-buffering fix; +faststart would need a 2nd pass.
    _split_update(stage="splitting", percent=55,
                  message=f"အပိုင်း {expected} ပိုင်း ခွဲနေတယ်…"
                          + (" (720p လျှော့နေလို့ ကြာနိုင်တယ်)" if smooth720 else ""))
    parts_dir = workdir / "parts"
    parts_dir.mkdir()
    if smooth720:
        codec_args = ["-vf", "scale='min(1280,iw)':-2",
                      "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
                      "-c:a", "aac", "-b:a", "128k"]
        exts = ("mp4",)
    else:
        codec_args = ["-c", "copy"]
        exts = ("mp4", "mkv")
    parts: list[Path] = []
    for ext in exts:
        pattern = str(parts_dir / f"part_%03d.{ext}")
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
               "-i", str(source),
               "-map", "0:v:0", "-map", "0:a?",
               *codec_args,
               "-avoid_negative_ts", "make_zero",
               "-f", "segment",
               "-segment_time", str(part_minutes * 60),
               "-reset_timestamps", "1"]
        if ext == "mp4":
            cmd += ["-segment_format", "mp4",
                    "-segment_format_options",
                    "movflags=frag_keyframe+empty_moov+default_base_moof"]
        cmd.append(pattern)
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
        parts = sorted(parts_dir.glob(f"part_*.{ext}"))
        if proc.returncode == 0 and parts:
            break
        logger.warning("split to .%s failed: %s", ext,
                       (proc.stderr or "")[-300:])
        for p in parts:
            p.unlink(missing_ok=True)
        parts = []
    if not parts:
        raise RuntimeError("အပိုင်းခွဲမရပါ — Video format ကို စစ်ပါ")
    source.unlink(missing_ok=True)  # free disk before uploads
    _split_update(percent=70,
                  message=f"ခွဲပြီးပြီ ({len(parts)} ပိုင်း) — Upload စမယ်")

    # 4) Upload parts to Catbox (3 in parallel) ---------------------
    prefix = title.strip()
    ordered: list[Optional[dict[str, Any]]] = [None] * len(parts)
    done_count = 0
    done_lock = threading.Lock()

    def _upload_one(i: int, part_path: Path) -> None:
        nonlocal done_count
        size = part_path.stat().st_size
        size_mb = round(size / (1024 * 1024), 1)
        part_title = f"{prefix} Part {i}" if prefix else f"Part {i}"
        if size > PART_MAX_BYTES:
            entry = {
                "part": i, "title": part_title, "url": "",
                "sizeMB": size_mb,
                "error": f"{size_mb}MB က Host limit ကျော်နေတယ် — တစ်ပိုင်းမိနစ် လျှော့ပြီး ပြန်တင်ပါ",
            }
        else:
            try:
                link, host, temporary = _upload_part(part_path)
                entry = {"part": i, "title": part_title, "url": link,
                         "sizeMB": size_mb, "host": host,
                         "temporary": temporary}
            except Exception as exc:
                entry = {
                    "part": i, "title": part_title, "url": "",
                    "sizeMB": size_mb,
                    "error": f"Upload မရပါ ({exc}) — ပြန်ကြိုးစားပါ",
                }
        part_path.unlink(missing_ok=True)
        ordered[i - 1] = entry
        with done_lock:
            done_count += 1
            finished = done_count
        _split_update(
            stage="uploading",
            percent=70 + int(29 * finished / len(parts)),
            message=f"အပိုင်းတွေ တင်နေတယ်… {finished}/{len(parts)} ပိုင်း ပြီးပြီ",
            results=[r for r in ordered if r is not None],
        )

    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(_upload_one, i, part_path)
                   for i, part_path in enumerate(parts, start=1)]
        for fut in as_completed(futures):
            fut.result()  # surface unexpected worker errors
    results.extend(r for r in ordered if r is not None)



@app.get("/api/split-status")
def split_status(
    jobId: Optional[str] = None,
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    """Progress + results for the current/last split job (owner only)."""
    _require_owner(authorization)
    with _split_lock:
        state = dict(_split_state)
        state["results"] = list(_split_state["results"])
    if jobId and state["jobId"] and jobId != state["jobId"]:
        raise HTTPException(404, "Job မတွေ့ပါ — Server restart ဖြစ်သွားနိုင်တယ်၊ ပြန်စပါ")
    return state


# --------------------------------------------------------------------------
# Phone direct upload (owner only): parallel chunks -> split -> parts
# --------------------------------------------------------------------------
# 8MB chunks may arrive OUT OF ORDER (phone adapts 1-4 at once); each is
# stored by index and assembled in order on finish. Re-sending an
# already-received index is a safe no-op (idempotent retry).
# One active upload OR split job at a time (409 otherwise).
# LIMITS: max 3GB source; Render free disk is ephemeral/small, so a
# 3GB upload + parts may exceed disk and fail with a clear message;
# upload speed ceiling is the phone's internet upload speed and the
# app must stay open.

UPLOAD_CHUNK_BYTES = 8 * 1024 * 1024  # 8MB chunks; phone adapts 1-4 parallel
MAX_UPLOAD_BYTES = 3 * 1024 * 1024 * 1024       # 3GB phone upload ceiling
UPLOAD_ROOT = Path("/tmp/uploads")
UPLOAD_TTL_SECONDS = 6 * 3600
_upload_lock = threading.Lock()
_uploads: dict[str, dict[str, Any]] = {}


def _cleanup_old_uploads() -> None:
    cutoff = time.time() - UPLOAD_TTL_SECONDS
    with _upload_lock:
        stale = [uid for uid, u in _uploads.items()
                 if u["createdAt"] < cutoff and not u.get("finishing")]
        for uid in stale:
            shutil.rmtree(_uploads.pop(uid)["dir"], ignore_errors=True)
    if UPLOAD_ROOT.exists():
        for child in UPLOAD_ROOT.iterdir():
            try:
                if child.is_dir() and child.stat().st_mtime < cutoff:
                    shutil.rmtree(child, ignore_errors=True)
            except OSError:
                pass


def _get_upload(upload_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9a-f]{16,64}", upload_id or ""):
        raise HTTPException(422, "uploadId မမှန်ပါ")
    with _upload_lock:
        up = _uploads.get(upload_id)
    if not up:
        raise HTTPException(404, "Upload မတွေ့ပါ — Server restart ဖြစ်သွားနိုင်တယ်၊ အစက ပြန်တင်ပါ")
    return up


def _chunk_count(up: dict[str, Any]) -> int:
    return math.ceil(up["size"] / UPLOAD_CHUNK_BYTES)


def _upload_progress(up: dict[str, Any]) -> dict[str, Any]:
    with _upload_lock:
        received = up["received"]
        indexes = sorted(up["receivedChunks"])
    return {
        "uploadId": up["id"], "received": received, "size": up["size"],
        "percent": int(100 * received / up["size"]) if up["size"] else 100,
        "chunkSize": UPLOAD_CHUNK_BYTES, "chunkCount": _chunk_count(up),
        "receivedChunks": indexes,
    }

@app.post("/api/upload-init")
def upload_init(
    body: UploadInitIn,
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    """Start a chunked phone upload (owner only)."""
    _require_owner(authorization)
    if body.size > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "File က 3GB ကျော်နေတယ် — 3GB အောက် file သုံးပါ")
    _cleanup_old_uploads()
    with _split_lock:
        if _split_state["busy"]:
            raise HTTPException(409, "အပိုင်းခွဲ အလုပ်တစ်ခု လုပ်နေဆဲပါ — ပြီးမှ တင်ပါ")
    with _upload_lock:
        if any(not u.get("finishing") for u in _uploads.values()):
            raise HTTPException(409, "Upload တစ်ခု လုပ်နေဆဲပါ — ပြီးမှ ထပ်တင်ပါ")
        upload_id = uuid.uuid4().hex
        up_dir = UPLOAD_ROOT / upload_id
        up_dir.mkdir(parents=True, exist_ok=True)
        _uploads[upload_id] = {
            "id": upload_id, "dir": up_dir, "filename": body.filename,
            "size": body.size, "partMinutes": body.partMinutes,
            "title": body.title, "durationSec": body.durationSec,
            "smooth720": body.smooth720,
            "received": 0, "receivedChunks": set(),
            "createdAt": time.time(), "finishing": False,
        }
        up = _uploads[upload_id]
    logger.info("upload init %s size=%s", upload_id[:8], body.size)
    return _upload_progress(up)


@app.post("/api/upload-chunk")
async def upload_chunk(
    request: Request,
    uploadId: str,
    index: int,
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    """Receive one raw 8MB chunk (owner only). Chunks may arrive out
    of order (parallel upload); re-sending a received index is a safe
    no-op returning current progress."""
    _require_owner(authorization)
    up = _get_upload(uploadId)
    if up.get("finishing"):
        raise HTTPException(409, "Upload ပြီးဆုံးနေပြီ — စောင့်ပါ")
    count = _chunk_count(up)
    if index < 0 or index >= count:
        raise HTTPException(422, f"Chunk index မမှန်ပါ ({index}/{count})")
    data = await request.body()
    expected = min(UPLOAD_CHUNK_BYTES, up["size"] - index * UPLOAD_CHUNK_BYTES)
    if len(data) != expected:
        raise HTTPException(422, f"Chunk size မမှန်ပါ ({len(data)} != {expected}) — ပြန်ပို့ပါ")
    with _upload_lock:
        already = index in up["receivedChunks"]
    if not already:
        chunk_path = up["dir"] / f"chunk_{index:06d}"
        tmp_path = up["dir"] / f"chunk_{index:06d}.{uuid.uuid4().hex[:8]}.tmp"
        tmp_path.write_bytes(data)
        os.replace(tmp_path, chunk_path)  # atomic; duplicate races are harmless
        with _upload_lock:
            if index not in up["receivedChunks"]:
                up["receivedChunks"].add(index)
                up["received"] += len(data)
    return _upload_progress(up)

@app.post("/api/upload-cancel")
def upload_cancel(
    body: UploadFinishIn,
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    """Cancel + delete an in-progress chunked upload (owner only)."""
    _require_owner(authorization)
    up = _get_upload(body.uploadId)
    if up.get("finishing"):
        raise HTTPException(409, "အပိုင်းခွဲနေပြီ — ရပ်လို့မရပါ")
    with _upload_lock:
        _uploads.pop(up["id"], None)
    shutil.rmtree(up["dir"], ignore_errors=True)
    return {"ok": True, "message": "Upload ရပ်လိုက်ပြီ"}


@app.get("/api/upload-status")
def upload_status(
    uploadId: str,
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    """Received bytes / percent for a chunked upload (owner only)."""
    _require_owner(authorization)
    return _upload_progress(_get_upload(uploadId))


def _run_uploaded_split_job(job_id: str, up: dict[str, Any]) -> None:
    workdir = Path(tempfile.mkdtemp(prefix="aks-split-", dir="/tmp"))
    results: list[dict[str, Any]] = []
    try:
        _split_update(stage="assembling", percent=2,
                      message="အပိုင်းတွေ ပေါင်းနေတယ်…")
        source = workdir / "source.mp4"
        free = shutil.disk_usage("/tmp").free
        if free < up["size"] * 2 + 200 * 1024 * 1024:
            raise RuntimeError(
                "Server disk နေရာ မလောက်ပါ "
                f"(လွတ် {free // (1024*1024)}MB) — file သေးတာ သုံးပါ"
            )
        with source.open("wb") as out:
            for i in range(_chunk_count(up)):
                chunk_path = up["dir"] / f"chunk_{i:06d}"
                with chunk_path.open("rb") as fh:
                    shutil.copyfileobj(fh, out, 1024 * 1024)
                chunk_path.unlink(missing_ok=True)
        if source.stat().st_size != up["size"]:
            raise RuntimeError("ပေါင်းပြီးသား file size မကိုက်ပါ — အစက ပြန်တင်ပါ")
        _split_and_upload(source, workdir, up["partMinutes"], up["title"], results,
                          duration_hint=up.get("durationSec", 0),
                          smooth720=bool(up.get("smooth720")))
        ok_count = sum(1 for r in results if r.get("url"))
        _split_update(stage="done", percent=100, results=results,
                      message=f"ပြီးပြီ ✅ {ok_count}/{len(results)} ပိုင်း ရပါတယ်")
        logger.info("uploaded split job %s done: %s/%s parts",
                    job_id, ok_count, len(results))
    except Exception as exc:
        logger.warning("uploaded split job %s failed: %s", job_id, exc)
        _split_update(stage="error", error=str(exc), results=results,
                      message=f"❌ {exc}")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
        shutil.rmtree(up["dir"], ignore_errors=True)
        with _upload_lock:
            _uploads.pop(up["id"], None)
        _split_update(busy=False, finishedAt=now_ms())


@app.post("/api/upload-finish")
def upload_finish(
    body: UploadFinishIn,
    authorization: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    """Assemble chunks and start split pipeline. Returns {jobId} for
    /api/split-status polling (owner only)."""
    _require_owner(authorization)
    up = _get_upload(body.uploadId)
    if up["received"] != up["size"] or len(up["receivedChunks"]) != _chunk_count(up):
        raise HTTPException(
            422,
            f"Upload မပြည့်သေးပါ ({up['received']}/{up['size']} bytes) — ဆက်တင်ပါ",
        )
    with _split_lock:
        if _split_state["busy"]:
            raise HTTPException(409, "အလုပ်တစ်ခု လုပ်နေဆဲပါ — ပြီးမှ ထပ်စပါ")
        job_id = uuid.uuid4().hex[:12]
        _split_state.update({
            "jobId": job_id, "busy": True, "stage": "queued", "percent": 0,
            "message": "စတင်နေတယ်…", "results": [], "error": None,
            "startedAt": now_ms(), "finishedAt": None,
        })
    with _upload_lock:
        up["finishing"] = True
    thread = threading.Thread(
        target=_run_uploaded_split_job, args=(job_id, up), daemon=True,
    )
    thread.start()
    return {"jobId": job_id, "stage": "queued", "percent": 0,
            "message": "စတင်နေတယ်…"}


# --------------------------------------------------------------------------
# Optional Telethon worker: owner forwards poster + video -> split + draft
# --------------------------------------------------------------------------
# Guarded by ENABLE_TELETHON=1 plus TELEGRAM_API_ID / TELEGRAM_API_HASH /
# TELEGRAM_BOT_TOKEN. Telethon is imported lazily so the API runs fine
# without it. Split parts remain on local ephemeral disk (no free
# storage); the Firestore draft's links must be filled in the Owner
# Panel - this limitation is stated to the owner in the bot reply.

_TELETHON_DIR = Path(os.environ.get("TELETHON_WORKDIR") or "/tmp/aks-stream-telethon")
_latest_poster: dict[str, Any] = {}


def _create_series_draft(title: str, part_files: list[str],
                         poster_file: Optional[str]) -> str:
    db = get_db()
    ref = db.collection("series").document()
    episodes = [
        {
            "title": f"Part {i}",
            "direct1": "",
            "tier": "vip1",
            "order": i - 1,
        }
        for i in range(1, len(part_files) + 1)
    ]
    ref.set({
        "title": title[:200] or "Untitled Series",
        "category": "3d",
        "tier": "vip1",
        "freeLimit": 3,
        "poster": "",
        "episodes": episodes,
        "draft": True,
        "source": "telethon",
        "splitMinutes": split_minutes(),
        "localParts": part_files,
        "posterLocalFile": poster_file,
        "createdBy": OWNER_UID,
        "createdAt": now_ms(),
        "createdAtMs": now_ms(),
        "updatedAt": now_ms(),
        "updatedAtMs": now_ms(),
    })
    return ref.id


async def _run_cmd(args: list[str], timeout: int = 3600) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, "command timed out"
    return proc.returncode or 0, out.decode("utf-8", "replace")[-2000:]


async def _split_video(source: Path, out_dir: Path) -> list[Path]:
    """FFmpeg stream-copy split into SPLIT_MINUTES segments."""
    out_dir.mkdir(parents=True, exist_ok=True)
    seconds = split_minutes() * 60
    for ext in ("mp4", source.suffix.lstrip(".") or "mkv"):
        pattern = str(out_dir / f"part_%03d.{ext}")
        code, log = await _run_cmd([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(source),
            "-map", "0:v:0", "-map", "0:a?",
            "-c", "copy",
            "-f", "segment",
            "-segment_time", str(seconds),
            "-reset_timestamps", "1",
            pattern,
        ])
        parts = sorted(out_dir.glob(f"part_*.{ext}"))
        if code == 0 and parts:
            return parts
        logger.warning("ffmpeg split to .%s failed (code=%s): %s",
                       ext, code, log.strip()[-500:])
        for part in parts:
            part.unlink(missing_ok=True)
    return []


async def run_telethon_worker() -> None:
    api_id = _env_int("TELEGRAM_API_ID", 0)
    api_hash = _env("TELEGRAM_API_HASH")
    bot_token = _env("TELEGRAM_BOT_TOKEN")
    if not (api_id and api_hash and bot_token and owner_tg_id()):
        logger.warning(
            "ENABLE_TELETHON=1 but TELEGRAM_API_ID / TELEGRAM_API_HASH / "
            "TELEGRAM_BOT_TOKEN / OWNER_TG_ID incomplete; worker disabled"
        )
        return
    try:
        from telethon import TelegramClient, events
    except ImportError:
        logger.warning("telethon package not installed; worker disabled")
        return

    _TELETHON_DIR.mkdir(parents=True, exist_ok=True)
    session = str(_TELETHON_DIR / "aks_stream_bot")
    client = TelegramClient(session, api_id, api_hash)

    @client.on(events.NewMessage(incoming=True))
    async def _on_owner_message(event: Any) -> None:
        # Only the owner, only in a private chat with the bot.
        if event.sender_id != owner_tg_id() or not event.is_private:
            return
        caption = (event.message.message or "").strip()
        try:
            is_video = bool(event.video) or (
                bool(event.document)
                and str(getattr(event.document, "mime_type", ""))
                .startswith("video/")
            )
            if event.photo and not is_video:
                poster_path = await event.download_media(
                    file=str(_TELETHON_DIR / f"poster_{uuid.uuid4().hex[:8]}.jpg")
                )
                _latest_poster.update(
                    {"file": str(poster_path), "caption": caption,
                     "atMs": now_ms()}
                )
                await event.reply(
                    "🖼 Poster saved. Now forward the video and I will "
                    f"split it into {split_minutes()}-minute parts."
                )
                return
            if not is_video:
                return

            await event.reply("⬇️ Downloading video…")
            job_dir = _TELETHON_DIR / uuid.uuid4().hex[:12]
            job_dir.mkdir(parents=True, exist_ok=True)
            downloaded = await event.download_media(file=str(job_dir / "source"))
            if not downloaded:
                await event.reply("❌ Download failed - please forward it again.")
                return
            source = Path(downloaded)
            await event.reply(
                f"✂️ Splitting into {split_minutes()}-minute parts (FFmpeg -c copy)…"
            )
            parts = await _split_video(source, job_dir / "parts")
            if not parts:
                await event.reply(
                    "❌ FFmpeg could not split this file. "
                    "Try an MP4/MKV with H.264 video."
                )
                return

            title = caption.splitlines()[0].strip() if caption else ""
            if not title and _latest_poster.get("caption"):
                title = str(_latest_poster["caption"]).splitlines()[0].strip()
            if not title:
                title = source.stem.replace("_", " ").strip() or "Untitled Series"
            poster_file = _latest_poster.get("file")
            series_id = await asyncio.to_thread(
                _create_series_draft,
                title,
                [str(p) for p in parts],
                str(poster_file) if poster_file else None,
            )
            _latest_poster.clear()
            await event.reply(
                f"✅ Split done: {len(parts)} part(s) of ~{split_minutes()} min.\n"
                f"Series draft created: {title}\n"
                f"Draft ID: {series_id} (category 3d, tier vip1, freeLimit 3)\n\n"
                "⚠️ Parts are split on the server's local disk only - "
                "there is no free storage attached, so they are not "
                "publicly reachable. Upload the parts to your host, "
                "then re-upload the video from your device in the Owner "
                "Panel (📱 Video တင်ရန်) to publish the parts."
            )
            logger.info("Telethon draft %s created with %d parts",
                        series_id, len(parts))
        except Exception as exc:
            logger.exception("Telethon handler error: %s", type(exc).__name__)
            try:
                await event.reply(f"❌ Something failed: {type(exc).__name__}")
            except Exception:
                pass

    try:
        await client.start(bot_token=bot_token)
        logger.info("Telethon worker connected as bot")
        await client.run_until_disconnected()
    except asyncio.CancelledError:
        await client.disconnect()
        raise
    except Exception as exc:
        logger.error("Telethon worker stopped: %s", type(exc).__name__)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=_env_int("PORT", 8080))
