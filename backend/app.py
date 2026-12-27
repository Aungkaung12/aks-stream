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
disk and are NOT publicly reachable. The draft's episode embed/direct
links are intentionally left empty for the owner to fill in from the
Owner Panel after uploading the parts somewhere. The owner is notified
of exactly that in Telegram.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import re
import time
import uuid
from collections import defaultdict, deque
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
    from firebase_admin import credentials, firestore
except Exception:  # pragma: no cover - import guard
    firebase_admin = None  # type: ignore[assignment]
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
MAX_BODY_BYTES = 12 * 1024 * 1024            # hard request-body ceiling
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
        order_ref.set(order_doc)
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
    logger.info("Order %s pending (%s), owner notified=%s",
                order_id, pending_reason, notified)
    return {
        "status": "pending",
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
            "embed": "",
            "direct1": "",
            "direct2": "",
            "tier": "vip1",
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
                "then fill each episode's embed/direct links (and the "
                "poster) in the Owner Panel and publish the draft."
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
