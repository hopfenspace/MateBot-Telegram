"""
MateBot telegram utility library
"""

import sys
import json
import asyncio
import inspect
import logging
import traceback
from typing import Any, Awaitable, Callable, List, Optional

import telegram.ext

from matebot_sdk import exceptions

from . import client, config, shared_messages


MAX_TRACEBACK_LENGTH: int = telegram.constants.MessageLimit.MAX_TEXT_LENGTH - 96
SHARED_MESSAGE_EDIT_RETRIES: int = 3
SHARED_MESSAGE_EDIT_RETRY_DELAY: float = 1.0

_logger = logging.getLogger("util")
_auto_send_lock = asyncio.Lock()


def get_callback_message(query: telegram.CallbackQuery) -> telegram.Message:
    """
    Get the message of a callback query, which can be used to e.g. edit or answer it

    Telegram only provides the chat and the ID of old messages, which are therefore considered
    "inaccessible". However, those are still enough to interact with the message.
    """

    message = query.message
    if isinstance(message, telegram.InaccessibleMessage):
        message = telegram.Message(message_id=message.message_id, date=message.date, chat=message.chat)
        message.set_bot(query.get_bot())
    return message


async def safe_call(
        default: Callable[[], Awaitable[Any]],
        fallback: Callable[[], Optional[Awaitable[Any]]],
        use_result: bool = False,
        logger: logging.Logger = None
) -> Any:
    try:
        result = await default()
        return result if use_result else True
    except telegram.error.BadRequest as exc:
        if not str(exc).startswith("Can't parse entities"):
            raise
        logger = logger or _logger
        logger.exception(f"Calling sender function {default} failed due to entity parsing problems: {exc!s}")
        result = fallback()
        if inspect.isawaitable(result):
            result = await result
        logger.debug(f"Calling fallback function {fallback} was successful instead.")
        return result if use_result else False


async def send_auto_share_messages(
        bot: telegram.Bot,
        share_type: shared_messages.ShareType,
        share_id: int,
        text: str,
        logger: Optional[logging.Logger] = None,
        keyboard: Optional[telegram.InlineKeyboardMarkup] = None,
        excluded: List[int] = None,
        try_parse_mode: str = telegram.constants.ParseMode.MARKDOWN,
        disable_notification: bool = True,
        job_queue: Optional[telegram.ext.JobQueue] = None
) -> bool:
    if job_queue is not None:
        async def _send_auto_share_messages(_):
            await send_auto_share_messages(
                bot,
                share_type,
                share_id,
                text,
                logger,
                keyboard,
                excluded,
                try_parse_mode,
                disable_notification,
                None
            )

        (logger or _logger).debug(f"Detaching auto share message call for {share_type} {share_id} to job queue")
        job_queue.run_once(_send_auto_share_messages, 0, job_kwargs={"misfire_grace_time": None})
        return True

    logger = logger or _logger
    excluded = excluded or []
    if not hasattr(config.config.auto_forward, share_type.value):
        logger.warning(f"No auto-forward rules defined for {share_type}!")
        return False
    receivers = getattr(config.config.auto_forward, share_type.value)
    logger.debug(f"Configured receivers of {share_type} ({share_id}) auto-forward: {receivers}")
    for receiver in receivers:
        async with _auto_send_lock:
            shared_message = client.client.shared_messages.get_messages(share_type, share_id)
            if receiver in [int(m.chat_id) for m in shared_message] + excluded:
                continue
            message = await safe_call(
                lambda: bot.send_message(
                    chat_id=receiver,
                    text=text,
                    parse_mode=try_parse_mode,
                    disable_notification=disable_notification,
                    reply_markup=keyboard,
                ),
                lambda: bot.send_message(
                    chat_id=receiver,
                    text=text,
                    disable_notification=disable_notification,
                    reply_markup=keyboard,
                ),
                use_result=True
            )
            client.client.shared_messages.add_message_by(share_type, share_id, message.chat_id, message.message_id)
            logger.debug(f"Added message {message.message_id} in chat {message.chat_id} to {share_type} ({share_id})")
    return True


async def _edit_shared_message(
        bot: telegram.Bot,
        text: str,
        logger: logging.Logger,
        retries: int = SHARED_MESSAGE_EDIT_RETRIES,
        retry_delay: float = SHARED_MESSAGE_EDIT_RETRY_DELAY,
        **kwargs
) -> None:
    """
    Edit a shared message, ignoring unchanged content and retrying on timeouts
    """

    for attempt in range(retries + 1):
        try:
            await bot.edit_message_text(text=text, **kwargs)
            return
        except telegram.error.BadRequest as exc:
            if not str(exc).startswith("Message is not modified: specified new message content"):
                raise
            return
        except telegram.error.TimedOut:
            if attempt >= retries:
                raise
            logger.warning(
                f"Editing message {kwargs.get('message_id')} in chat {kwargs.get('chat_id')} "
                f"timed out, retrying ({attempt + 1}/{retries})..."
            )
            await asyncio.sleep(retry_delay * (attempt + 1))


async def update_all_shared_messages(
        bot: telegram.Bot,
        share_type: shared_messages.ShareType,
        share_id: int,
        text: str,
        logger: Optional[logging.Logger] = None,
        keyboard: Optional[telegram.InlineKeyboardMarkup] = None,
        try_parse_mode: str = telegram.constants.ParseMode.MARKDOWN,
        delete_shared_messages: bool = False,
        job_queue: Optional[telegram.ext.JobQueue] = None
) -> bool:
    if job_queue is not None:
        async def _update_all_shared_messages(_):
            await update_all_shared_messages(
                bot,
                share_type,
                share_id,
                text,
                logger,
                keyboard,
                try_parse_mode,
                delete_shared_messages,
                None
            )

        (logger or _logger).debug(f"Detaching update share message call for {share_type} {share_id} to job queue")
        job_queue.run_once(_update_all_shared_messages, 0, job_kwargs={"misfire_grace_time": None})
        return True

    logger = logger or _logger
    msgs = client.client.shared_messages.get_messages(share_type, share_id)
    logger.debug(f"Found {len(msgs)} shared messages for {share_type} ({share_id})")
    success = True
    for msg in msgs:
        try:
            await safe_call(
                lambda msg=msg: _edit_shared_message(
                    bot,
                    text,
                    logger,
                    chat_id=msg.chat_id,
                    message_id=msg.message_id,
                    parse_mode=try_parse_mode,
                    reply_markup=keyboard
                ),
                lambda msg=msg: _edit_shared_message(
                    bot,
                    text,
                    logger,
                    chat_id=msg.chat_id,
                    message_id=msg.message_id,
                    reply_markup=keyboard
                )
            )
        except telegram.error.TelegramError as exc:
            success = False
            # Other errors may be temporary, and the event of the core often leads to another attempt
            done = isinstance(
                exc, (telegram.error.BadRequest, telegram.error.ChatMigrated, telegram.error.Forbidden)
            )
            logger.warning(
                f"Failed to update message {msg.message_id} in chat {msg.chat_id} "
                f"by {share_type} ({share_id}): {type(exc).__name__}: {exc!s}"
            )
        else:
            done = True
            logger.debug(f"Updated message {msg.message_id} in chat {msg.chat_id} by {share_type} ({share_id})")
        if delete_shared_messages and done:
            client.client.shared_messages.delete_message(msg)
            logger.debug(f"Dropped the database entry of message {msg.message_id} in chat {msg.chat_id}")
    if success:
        logger.debug("Successfully updated all shared messages")
    else:
        logger.warning(f"Failed to update at least one shared message for {share_type} {share_id}")
    return success


async def log_error(update: Optional[telegram.Update], context: telegram.ext.CallbackContext) -> None:
    """
    Log any error and its traceback to sys.stdout and send it to developers

    :param update: Telegram Update where the error probably occurred
    :type update: Optional[telegram.Update]
    :param context: context of the error
    :type context: telegram.ext.CallbackContext
    :return: None
    """

    logger = logging.getLogger("error")
    if update is None:
        logger.warning("Error handler called without Update object. Check for network/connection errors!")
        try:
            await context.bot.get_me()
        except telegram.error.TelegramError:
            logger.error("Network check failed. Telegram API seems to be unreachable.")
        else:
            logger.debug("Network check succeeded. Telegram API seems to be reachable.")

    exc = getattr(context, "error", None) or sys.exc_info()[1]
    if exc is None:
        logger.error("Error handler called without an exception. Stack trace following as debug message...")
        logger.debug("".join(traceback.format_stack()))
        return

    cls, tb = type(exc), exc.__traceback__
    logger.exception(
        f"Something raised an unhandled {cls} exception, it will be sent to the developers",
        exc_info=exc
    )
    if tb is None:
        logger.error("Traceback information is missing")

    async def send_to(env, rcv, text, parse_mode, extra_text=None) -> None:
        try:
            msg = await env.bot.send_message(rcv, text, parse_mode=parse_mode)
            if extra_text is not None:
                await msg.reply_text(extra_text, parse_mode=parse_mode, do_quote=True)
        except telegram.error.TelegramError:
            logger.exception(f"Error while sending logs to {rcv}!")
            try:
                await env.bot.send_message(rcv, "*An error has occurred, but it crashed the error handler!*")
            except Exception as e:
                logger.critical(f"{type(e).__name__} in the additional fallback error handler!", exc_info=True)
                raise
            logger.info("A shortened error message has been emitted successfully.")

    trace = "Missing traceback information. See logs."
    if tb is not None:
        # Only keep the end of long tracebacks, since the length of Telegram messages is limited
        lines = traceback.format_exception(cls, exc, tb)
        while len(lines) > 1 and len(str(lines)) > MAX_TRACEBACK_LENGTH:
            lines.pop(0)
        trace = f"```\n{lines}```"

    for receiver in config.config.chats.notification:
        await send_to(
            context,
            receiver,
            f"Unhandled exception: {exc}",
            None
        )

    for receiver in config.config.chats.stacktrace:
        await send_to(
            context,
            receiver,
            trace,
            "Markdown"
        )

    for receiver in config.config.chats.debugging:
        extra = "No Update object found."
        if update is not None:
            extra = json.dumps(update.to_dict(), indent=2, sort_keys=True)
        await send_to(
            context,
            receiver,
            trace,
            "Markdown",
            f"Extended debug information:\n```\n{extra}```"
        )


async def execute_func(func: Callable[..., Optional[Awaitable]], logger: logging.Logger, *args, **kwargs):
    """
    Execute the given function or coroutine function and await its result, if necessary
    """

    result = func(*args, **kwargs)
    if result is not None:
        if not inspect.isawaitable(result):
            raise TypeError(f"'run' should return Optional[Awaitable[None]], but got {type(result)}")

        try:
            return await result
        except exceptions.APIException as exc:
            logger.warning(f"Unhandled exception from {result}: {type(exc).__name__}")
            raise
        except Exception as exc:
            logger.warning(
                f"Unhandled exception from {result}: {type(exc).__name__}",
                exc_info=True
            )
            raise
