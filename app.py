import os
import re
import asyncio
import threading
import logging

from flask import Flask, request, jsonify
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import (
    UsernameInvalidError,
    UsernameNotOccupiedError,
    FloodWaitError
)

# ============== CONFIG ==============

API_ID = int(os.getenv("API_ID", "0"))
API_HASH = os.getenv("API_HASH", "")
STRING_SESSION = os.getenv("STRING_SESSION", "")

if not API_ID or not API_HASH or not STRING_SESSION:
    raise RuntimeError(
        "Missing API_ID, API_HASH or STRING_SESSION"
    )

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("TelegramUsernameAPI")

app = Flask(__name__)

# ============== ASYNC LOOP ==============

loop = asyncio.new_event_loop()
client = None
ready = threading.Event()
lookup_lock = asyncio.Lock()


def run_loop():
    asyncio.set_event_loop(loop)
    loop.run_forever()


threading.Thread(
    target=run_loop,
    daemon=True
).start()


async def initialize():
    global client

    client = TelegramClient(
        StringSession(STRING_SESSION),
        API_ID,
        API_HASH
    )

    await client.connect()

    if not await client.is_user_authorized():
        raise RuntimeError("Telegram session is not authorized")

    logger.info("Telegram connected successfully")


def startup():
    future = asyncio.run_coroutine_threadsafe(
        initialize(), loop
    )
    future.result(timeout=60)
    ready.set()


startup()

# ============== USER LOOKUP ==============

async def lookup_username(username):
    async with lookup_lock:
        entity = await client.get_entity(username)

        return {
            "id": entity.id,
            "username": entity.username,
            "first_name": entity.first_name,
            "last_name": entity.last_name,
            "is_bot": bool(entity.bot),
            "is_verified": bool(entity.verified)
        }


# ============== ROUTES ==============

@app.route("/", methods=["GET"])
def home():
    return jsonify({
        "service": "Telegram Username Finder API",
        "version": "1.0",
        "status": "online",
        "endpoints": {
            "health": "/health",
            "find": "/find?username=telegram"
        }
    })


@app.route("/health", methods=["GET"])
def health():
    connected = bool(client and client.is_connected())

    return jsonify({
        "status": "online" if connected else "offline",
        "telegram_connected": connected
    }), 200 if connected else 503


@app.route("/find", methods=["GET"])
def find():
    username = request.args.get("username", "").strip()
    username = username.removeprefix("@")

    if not re.fullmatch(r"[A-Za-z0-9_]{5,32}", username):
        return jsonify({
            "success": False,
            "error": "Invalid username"
        }), 400

    if not ready.is_set():
        return jsonify({
            "success": False,
            "error": "Service unavailable"
        }), 503

    try:
        future = asyncio.run_coroutine_threadsafe(
            lookup_username(username),
            loop
        )

        data = future.result(timeout=30)

        return jsonify({
            "success": True,
            "data": data
        })

    except (
        UsernameInvalidError,
        UsernameNotOccupiedError
    ):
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

    except Exception:
        logger.exception("Username lookup failed")

        return jsonify({
            "success": False,
            "error": "Lookup failed"
        }), 500


# ============== RUN ==============

if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", "8000"))
    )
