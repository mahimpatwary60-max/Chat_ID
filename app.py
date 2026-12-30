
import os
import re
import asyncio
import logging
import threading
from concurrent.futures import TimeoutError as FutureTimeout

from flask import Flask, request, jsonify
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import (
    UsernameInvalidError,
    UsernameNotOccupiedError,
    FloodWaitError,
    RPCError
)

# ---------------- CONFIG ----------------

API_ID = int(os.getenv("API_ID", "0"))
API_HASH = os.getenv("API_HASH", "")
STRING_SESSION = os.getenv("STRING_SESSION", "")

if not API_ID or not API_HASH or not STRING_SESSION:
    raise RuntimeError("Missing API_ID, API_HASH or STRING_SESSION")

# ---------------- LOGGING ----------------

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("TelegramAPI")

# ---------------- FLASK ----------------

app = Flask(__name__)

# ---------------- TELETHON LOOP ----------------

loop = asyncio.new_event_loop()
loop_ready = threading.Event()
telegram_client = None
telegram_connected = False


def event_loop_worker():
    asyncio.set_event_loop(loop)
    loop_ready.set()
    loop.run_forever()


loop_thread = threading.Thread(
    target=event_loop_worker,
    daemon=True
)
loop_thread.start()

if not loop_ready.wait(timeout=15):
    raise RuntimeError("Async event loop failed to start")


async def initialize_telegram():
    global telegram_client, telegram_connected

    telegram_client = TelegramClient(
        StringSession(STRING_SESSION),
        API_ID,
        API_HASH,
        connection_retries=5,
        retry_delay=2,
        timeout=20
    )

    await telegram_client.connect()

    if not await telegram_client.is_user_authorized():
        raise RuntimeError("Telegram session is not authorized")

    telegram_connected = True
    logger.info("Telegram connected successfully")


init_future = asyncio.run_coroutine_threadsafe(
    initialize_telegram(),
    loop
)

try:
    init_future.result(timeout=60)
except Exception:
    logger.exception("Telegram initialization failed")
    raise


# ---------------- USERNAME CLEANER ----------------

def clean_username(value):
    if not value:
        return None

    value = value.strip()

    value = re.sub(
        r"^https?://(www\.)?t\.me/",
        "",
        value,
        flags=re.IGNORECASE
    )

    value = value.split("?")[0].strip("/")
    value = value.lstrip("@").strip()

    if not re.fullmatch(r"[A-Za-z0-9_]{5,32}", value):
        return None

    return value


# ---------------- LOOKUP ----------------

async def lookup_username(username):
    if not telegram_client or not telegram_client.is_connected():
        raise ConnectionError("Telegram is not connected")

    entity = await telegram_client.get_entity(username)

    result = {
        "success": True,
        "username": username,
        "id": entity.id,
        "type": entity.__class__.__name__
    }

    if hasattr(entity, "first_name"):
        result["first_name"] = entity.first_name

    if hasattr(entity, "last_name"):
        result["last_name"] = entity.last_name

    if hasattr(entity, "title"):
        result["title"] = entity.title

    if hasattr(entity, "bot"):
        result["is_bot"] = entity.bot

    if hasattr(entity, "verified"):
        result["verified"] = entity.verified

    return result


# ---------------- ROUTES ----------------

@app.route("/", methods=["GET"])
def home():
    return jsonify({
        "success": True,
        "message": "Telegram Username API is running",
        "endpoints": ["/health", "/find?username=telegram"]
    })


@app.route("/health", methods=["GET"])
def health():
    connected = (
        telegram_client is not None
        and telegram_client.is_connected()
        and telegram_connected
    )

    return jsonify({
        "success": True,
        "status": "online",
        "telegram_connected": connected
    }), 200 if connected else 503


@app.route("/find", methods=["GET"])
def find_user():
    raw_username = request.args.get("username", "")
    username = clean_username(raw_username)

    if not username:
        return jsonify({
            "success": False,
            "error": "Invalid username"
        }), 400

    if not telegram_connected:
        return jsonify({
            "success": False,
            "error": "Telegram is not connected"
        }), 503

    try:
        future = asyncio.run_coroutine_threadsafe(
            lookup_username(username),
            loop
        )

        result = future.result(timeout=60)
        return jsonify(result), 200

    except FutureTimeout:
        logger.error("Lookup timed out for username: %s", username)
        future.cancel()

        return jsonify({
            "success": False,
            "error": "Telegram request timed out."
        }), 504

    except UsernameInvalidError:
        return jsonify({
            "success": False,
            "error": "Invalid Telegram username"
        }), 400

    except UsernameNotOccupiedError:
        return jsonify({
            "success": False,
            "error": "Username not found"
        }), 404

    except FloodWaitError as exc:
        return jsonify({
            "success": False,
            "error": "Telegram rate limit",
            "retry_after": exc.seconds
        }), 429

    except (ConnectionError, RPCError) as exc:
        logger.exception("Telegram lookup error")

        return jsonify({
            "success": False,
            "error": "Telegram lookup failed",
            "error_type": type(exc).__name__
        }), 502

    except Exception as exc:
        logger.exception("Unexpected lookup error")

        return jsonify({
            "success": False,
            "error": "Internal lookup error",
            "error_type": type(exc).__name__
        }), 500


# ---------------- STARTUP ----------------

if __name__ == "__main__":
    port = int(os.getenv("PORT", "10000"))
    app.run(host="0.0.0.0", port=port)
