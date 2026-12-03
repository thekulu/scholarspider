"""Localize console output and send both log languages to the web page."""

from __future__ import annotations

import copy
import json
import logging
import os

if __package__:
    from .messages_en import ENGLISH
else:
    from messages_en import ENGLISH

LOG_FRAME_PREFIX = "SCHOLARSPIDER_LOG "


class Message(str):
    """A Chinese message with its English rendering, including any arguments."""

    def __new__(cls, chinese: str, english: str):
        value = super().__new__(cls, chinese)
        value.english = english
        return value


def english_detail(value) -> str:
    if (isinstance(value, BaseException) and len(value.args) == 1
            and isinstance(value.args[0], Message)):
        value = value.args[0]
    if isinstance(value, Message):
        return value.english
    text = str(value)
    return ENGLISH.get(text, text)


def message(template: str, *args) -> Message:
    english = ENGLISH.get(template, template)
    if not args:
        return Message(template, english)
    translated = tuple(english_detail(arg) if isinstance(arg, (BaseException, Message)) else arg
                       for arg in args)
    return Message(template % args, english % translated)


def console_text(value, *args) -> str:
    chinese = os.environ.get("SCHOLARSPIDER_LANG") in {"zh", "zh-CN"}
    if args:
        value = message(value, *args)
    return str(value) if chinese else english_detail(value)


def print_message(template: str, *args) -> None:
    value = message(template, *args)
    if os.environ.get("SCHOLARSPIDER_LOG_FRAMES") == "1":
        print(LOG_FRAME_PREFIX + json.dumps({"text": str(value), "en": value.english}))
    else:
        print(console_text(value))


class LocalizedFormatter(logging.Formatter):
    def english(self, record: logging.LogRecord) -> str:
        localized = copy.copy(record)
        localized.exc_text = None
        localized.msg = english_detail(record.msg)
        if isinstance(record.args, tuple):
            localized.args = tuple(
                english_detail(arg) if isinstance(arg, (BaseException, Message)) else arg
                for arg in record.args
            )
        return super().format(localized)

    def format(self, record: logging.LogRecord) -> str:
        if os.environ.get("SCHOLARSPIDER_LOG_FRAMES") == "1":
            return LOG_FRAME_PREFIX + json.dumps({
                "text": super().format(copy.copy(record)), "en": self.english(record),
            })
        if os.environ.get("SCHOLARSPIDER_LANG") in {"zh", "zh-CN"}:
            return super().format(record)
        return self.english(record)


def configure_console_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(LocalizedFormatter("%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
