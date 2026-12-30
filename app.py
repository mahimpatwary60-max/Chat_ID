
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
    FloodWaitError,
    RPCError
)

# =====================================
# CONFIGURATION
# =====================================

API_ID = int(os.getenv("API_ID", "0"))
API_HASH = os.getenv("API_HASH", "").strip()
STRING_SESSION = os.getenv("STRING_SESSION", "").strip()

if not API_ID or not API_HASH or not STRING_SESSION:
    raise RuntimeError(
        "Missing API_ID, API_HASH or STRING_SESSION"
    )

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)

logger = logging.getLogger("TelegramUsernameAPI")

app = Flask(__name__)

# =====================================
# PERSISTENT EVENT LOOP
# =====================================

telegram_loop = asyncio.new_event_loop()
telegram_client = None

loop_ready = threading.Event()
client_ready = threading.Event()
startup_error = None

lookup_lock = threading.Lock()


def event_loop_worker():
    asyncio.set_event_loop(telegram_loop)
    telegram_loop.run_forever()


loop_thread = threading.Thread(
    target=event_loop_worker,
    daemon=True,
    name="TelegramEventLoop"
)

loop_thread.start()


# =====================================
# TELEGRAM INITIALIZATION
# =====================================

async def initialize_telegram():
    global telegram_client

    telegram_client = TelegramClient(
        StringSession(STRING_SESSION),
        API_ID,
        API_HASH,
        auto_reconnect=True,
        connection_retries=5,
        retry_delay=2
    )

    await telegram_client.connect()

    if not await telegram_client.is_user_authorized():
        raise RuntimeError(
            "Telegram session is not authorized. Generate a new session."
        )

    logger.info("Telegram client connected successfully")


def start_telegram():
    global startup_error

    try:
        future = asyncio.run_coroutine_threadsafe(
            initialize_telegram(),
            telegram_loop
        )

        future.result(timeout=90)

        client_ready.set()

    except Exception as exc:
        startup_error = str(exc)

        logger.exception(
            "Telegram initialization failed"
        )

        raise


# Wait until the event loop is running
for _ in range(100):
    if loop_thread.is_alive():
        break
    threading.Event().wait(0.1)

start_telegram()


# =====================================
# USERNAME VALIDATION
# =====================================

def clean_username(value):

    if not value:
        return None

    value = value.strip()

    if value.startswith("https://t.me/"):
        value = value.replace(
            "https://t.me/", "", 1
        )

    elif value.startswith("http://t.me/"):
        value = value.replace(
            "http://t.me/", "", 1
        )

    value = value.split("?")[0]
    value = value.strip().lstrip("@").strip()

    if not re.fullmatch(
        r"[A-Za-z0-9_]{5,32}",
        value
    ):
        return None

    return value


# =====================================
# TELEGRAM LOOKUP
# =====================================

async def lookup_username(username):

    if not telegram_client:
        raise RuntimeError("Telegram client unavailable")

    if not telegram_client.is_connected():
        await telegram_client.connect()

    entity = await telegram_client.get_entity(
        "@" + username
    )

    return {
        "id": entity.id,
        "username": getattr(entity, "username", None),
        "first_name": getattr(entity, "first_name", None),
        "last_name": getattr(entity, "last_name", None),
        "is_bot": bool(getattr(entity, "bot", False)),
        "is_verified": bool(
            getattr(entity, "verified", False)
        ),
        "entity_type": type(entity).__name__
    }


# =====================================
# API RESPONSE HELPERS
# =====================================

def success(data):

    return jsonify({
        "success": True,
        "data": data
    })


def failure(message, status=400):

    return jsonify({
        "success": False,
        "error": message
    }), status


# =====================================
# HOME
# =====================================

@app.route("/", methods=["GET"])
def home():

    return jsonify({
        "service": "Telegram Username Finder API",
        "version": "2.0",
        "status": "online",
        "telegram_connected": bool(
            telegram_client
            and telegram_client.is_connected()
        ),
        "endpoints": {
            "health": "/health",
            "find": "/find?username=telegram"
        }
    })


# =====================================
# HEALTH CHECK
# =====================================

@app.route("/health", methods=["GET"])
def health():

    connected = bool(
        telegram_client
        and telegram_client.is_connected()
        and client_ready.is_set()
    )

    return jsonify({
        "success": connected,
        "service": "online",
        "telegram_connected": connected
    }), 200 if connected else 503


# =====================================
# FIND USERNAME
# =====================================

@app.route("/find", methods=["GET"])
def find():

    raw_username = request.args.get("username", "")
    username = clean_username(raw_username)

    if not username:
        return failure(
            "Invalid username. Provide a valid public username.",
            400
        )

    if not client_ready.is_set():
        return failure(
            "Telegram service is not ready.",
            503
        )

    if not telegram_loop.is_running():
        return failure(
            "Telegram event loop is unavailable.",
            503
        )

    try:

        # Serialize lookups
        with lookup_lock:

            future = asyncio.run_coroutine_threadsafe(
                lookup_username(username),
                telegram_loop
            )

            data = future.result(timeout=45)

        logger.info(
            "Lookup successful: @%s",
            username
        )

        return success(data)

    except (
        UsernameInvalidError,
        UsernameNotOccupiedError
    ):

        return failure(
            "Username not found.",
            404
        )

    except FloodWaitError as exc:

        logger.warning(
            "Telegram FloodWait: %s seconds",
            exc.seconds
        )

        response, status = failure(
            "Telegram rate limit. Try again later.",
            429
        )

        response.json["retry_after"] = exc.seconds

        return response, status

    except TimeoutError:

        logger.exception(
            "Username lookup timed out"
        )

        return failure(
            "Telegram request timed out.",
            504
        )

    except RPCError as exc:

        logger.exception(
            "Telegram RPC error"
        )

        return failure(
            "Telegram RPC error: " + type(exc).__name__,
            502
        )

    except Exception as exc:

        logger.exception(
            "Unexpected lookup error for @%s",
            username
        )

        return failure(
            "Lookup failed: " + type(exc).__name__,
            500
        )


# =====================================
# FAVICON
# =====================================

@app.route("/favicon.ico")
def favicon():
    return "", 204


# =====================================
# LOCAL START
# =====================================

if __name__ == "__main__":

    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", "8000")),
        debug=False
    )
