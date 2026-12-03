"""两个谁都需要的名字，放在这里是为了别让模块去 import 那个 5000 行的入口。

``LOG`` 保持同名（``academic_spider``），所以日志格式、级别、``assertLogs`` 的
断言对象都和拆之前一模一样。
"""
from __future__ import annotations

import logging

LOG = logging.getLogger("academic_spider")


def canonical_url(value: str) -> str:
    return value.split("#", 1)[0].strip()

