"""
MateBot's setup of the telegram Application, closely integrating the API callback server
"""

import logging
from typing import Optional

import telegram.ext
import tornado.httpserver

from matebot_sdk.exceptions import APIConnectionException, MateBotSDKException

from . import api_callback, client, commands, config, util


# Other loggers would be disabled while loading the logging configuration, since this module was already imported
logger = logging.getLogger()

RATE_LIMITER_MAX_RETRIES: int = 3

_callback_server: Optional[tornado.httpserver.HTTPServer] = None


async def _post_init(application: telegram.ext.Application) -> None:
    """
    Set up everything that requires network access before the bot starts to fetch updates
    """

    api_callback.APICallbackDispatcher(application.bot)
    try:
        client.client = await client.setup(application, config.config)
    except APIConnectionException as exc:
        logger.critical(
            f"Connecting to the API server failed! Please review your "
            f"config and ensure {config.config.server} is reachable: {exc!s}"
        )
        raise

    logger.debug("Setting up feature handlers (e.g. commands, queries, messages, callbacks) ...")
    await commands.setup(application)

    logger.debug("Adding error handler...")
    application.add_error_handler(util.log_error)

    logger.info("Starting API callback server...")
    start_api_callback_server()


async def _post_stop(_: telegram.ext.Application) -> None:
    """
    Shut down the callback server and SDK client after all handlers have been completed
    """

    if _callback_server is not None:
        _callback_server.stop()
        await _callback_server.close_all_connections()
        logger.debug("Stopped callback server")

    logger.debug(f"Closing HTTP connections to API server of {client.client} ...")
    try:
        await client.client.close()
    except MateBotSDKException as exc:
        logger.warning(f"Failed to properly close the connection to the API server: {exc.message}")


def start_api_callback_server() -> None:
    """
    Start the API callback server in the currently running event loop
    """

    global _callback_server
    if not config.config.callback.enabled:
        logger.info("Callbacks have been disabled in the configuration file.")
        return
    _callback_server = api_callback.APICallbackApp().listen(
        address=config.config.callback.address,
        port=config.config.callback.port
    )


def build(configuration: config.Configuration) -> telegram.ext.Application:
    """
    Create the Application, where at most `workers` updates will be handled at the same time
    """

    return (
        telegram.ext.ApplicationBuilder()
        .token(configuration.token)
        .concurrent_updates(configuration.workers)
        .rate_limiter(telegram.ext.AIORateLimiter(max_retries=RATE_LIMITER_MAX_RETRIES))
        .post_init(_post_init)
        .post_stop(_post_stop)
        .build()
    )
