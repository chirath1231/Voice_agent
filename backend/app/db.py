"""MongoDB storage: users and their voice agents.

Collections
  users   {_id, email (unique), name, password_hash, is_admin, created_at,
           google, twilio, whatsapp (see integrations.py, telephony.py, whatsapp.py)}
  agents  {_id, owner_id, slug (unique, the share link), name, tagline,
           instructions, greeting, voice, language, calendar_enabled, active,
           created_at, updated_at}
"""

from __future__ import annotations

from loguru import logger
from pymongo import ASCENDING, AsyncMongoClient

from .config import settings

client: AsyncMongoClient = AsyncMongoClient(
    settings.mongodb_uri,
    tz_aware=True,
    serverSelectionTimeoutMS=5000,
)
db = client[settings.mongodb_db]
users = db["users"]
agents = db["agents"]
whatsapp_chats = db["whatsapp_chats"]


async def init_db() -> bool:
    """Create indexes. Returns False (and logs) if MongoDB can't be reached."""
    try:
        await client.admin.command("ping")
        await users.create_index([("email", ASCENDING)], unique=True)
        await agents.create_index([("slug", ASCENDING)], unique=True)
        # One account per Twilio number (users without one are skipped).
        await users.create_index([("twilio.phone_number", ASCENDING)], unique=True, sparse=True)
        await agents.create_index([("owner_id", ASCENDING), ("created_at", ASCENDING)])
        # One account per WhatsApp number; one chat per (account, customer),
        # forgotten 24 h after the last message.
        await users.create_index([("whatsapp.number", ASCENDING)], unique=True, sparse=True)
        await whatsapp_chats.create_index([("owner_id", ASCENDING), ("customer", ASCENDING)], unique=True)
        await whatsapp_chats.create_index([("updated_at", ASCENDING)], expireAfterSeconds=24 * 3600)
    except Exception as e:  # noqa: BLE001 - keep serving; /api/health reports it
        logger.error(f"MongoDB is not reachable at {settings.mongodb_uri.split('@')[-1]}: {e}")
        return False
    logger.info(f"Connected to MongoDB database '{settings.mongodb_db}'")
    return True


async def db_ok() -> bool:
    try:
        await client.admin.command("ping")
        return True
    except Exception:  # noqa: BLE001
        return False


async def close_db() -> None:
    await client.close()
