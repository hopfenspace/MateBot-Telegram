"""
MateBot's special Telegram update filter collection
"""

from typing import Optional

import telegram.ext

from .. import client


class CommandMessageFilter(telegram.ext.filters.UpdateFilter):
    """
    Update filter for messages which are telegram bot commands starting with '/', except for those of other bots
    """

    def __init__(self, allow_edits: bool, *_):
        super().__init__()
        self.allow_edits = allow_edits

    def filter(self, update: telegram.Update) -> bool:
        if update.effective_message is None or (update.edited_message is not None and not self.allow_edits):
            return False
        msg = update.effective_message
        cmd = telegram.MessageEntity.BOT_COMMAND
        if msg.from_user.is_bot or not msg.entities or msg.entities[0].type != cmd or not msg.text.startswith("/"):
            return False
        _, _, bot_name = msg.parse_entity(msg.entities[0]).partition("@")
        return not bot_name or bot_name.lower() == client.client.bot.username.lower()


class ReplyMessageHandlerFilter(telegram.ext.filters.UpdateFilter):
    """
    Update filter to only allow messages which are a reply to a message from the bot

    Optionally restricts those messages to must contain a callback inline keyboard,
    where all available buttons have a known common command prefix.
    """

    def __init__(self, allow_edits: bool, callback_data_prefix: Optional[str] = None):
        super().__init__()
        self.allow_edits = allow_edits
        self.callback_data_prefix = callback_data_prefix

    def filter(self, update: telegram.Update) -> bool:
        if update.effective_message is None or (update.edited_message is not None and not self.allow_edits):
            return False
        reply_to = update.effective_message.reply_to_message
        if reply_to and reply_to.from_user.is_bot and reply_to.from_user.id == client.client.bot.id:
            if self.callback_data_prefix:
                markup = reply_to.reply_markup
                if markup is None:
                    return False
                for line in markup.inline_keyboard:
                    for button in line:
                        data = button.callback_data and str(button.callback_data)
                        if not data or not data.startswith(self.callback_data_prefix):
                            return False
            return True
        return False
