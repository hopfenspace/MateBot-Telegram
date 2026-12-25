"""
API callback handler collection for internal purposes only
"""

import logging

import telegram

from matebot_sdk import schemas

from .. import client, persistence
from ..api_callback import dispatcher


@dispatcher.register_for(schemas.EventType.USER_SOFTLY_DELETED)
async def _handle_user_softly_deleted(event: schemas.Event):
    logger = logging.getLogger("api-callback")
    user_id = int(event.data["id"])
    user = (await client.client.get_users(id=user_id))[0]
    assert not user.active

    telegram_user = client.client.find_telegram_user(user_id)
    with client.client.get_new_session() as session:
        session.query(persistence.TelegramUser).filter_by(user_id=user_id).delete()
        session.query(persistence.RegistrationProcess).filter_by(core_user_id=user_id).delete()
        session.commit()

    if telegram_user is None:
        logger.debug(f"No telegram user found for the deleted core user {user_id}")
        return
    telegram_id, _ = telegram_user
    logger.info(f"Deleted telegram user {telegram_id} (core user {user_id})")

    popped_messages = client.client.shared_messages.pop_all_messages_by_chat(chat_id=telegram_id)
    text = (
        "Your user account has been deleted. This is the last message from this bot. "
        "All data related to your user account has been deleted, too. If you want to "
        "use the bot in the future, you need to use /start to create a new user account."
    )
    try:
        await client.client.bot.send_message(telegram_id, text, disable_notification=False)
    except telegram.error.TelegramError as exc:
        # The user may have blocked the bot
        logger.warning(f"Failed to notify {telegram_id} about the deleted account: {type(exc).__name__}: {exc!s}")

    for msg in popped_messages:
        try:
            await client.client.bot.edit_message_text(
                "Your user account has been deleted. Access to this message has been blocked.",
                msg.chat_id,
                msg.message_id
            )
        except telegram.error.TelegramError as exc:
            # The user may have deleted the message or blocked the bot
            logger.warning(
                f"Failed to block message {msg.message_id} in chat {msg.chat_id}: {type(exc).__name__}: {exc!s}"
            )
