"""按名字打补丁，不管实现住在哪个模块。

拆包之后同一个函数可能被多个模块查找：`make_driver` 定义在 `spider.download`，
而 `academic_spider` 和 `spider.cnki` 都调用它。`patch.object(spider, "make_driver")`
只换掉门面上的那份绑定，于是**调用方在层模块里时补丁完全不起作用**——测试会
「通过」或「失败」，但两种情况都没验到想验的东西。

`patched(name, ...)` 把名字在所有持有它的模块上一起换掉：测试关心的是行为，不是
实现摆在哪个文件里。这比「把补丁目标改成当前实现所在模块」更稳——下次再搬家不用
再改一遍测试。
"""

from __future__ import annotations

import contextlib
from unittest import mock

from spider import academic_spider as spider
from spider import cnki, download, fallback, runtime, slider

# 门面在前：调用方在 main 里的名字靠它，层模块靠各自的绑定。
MODULES = (spider, runtime, slider, download, fallback, cnki)


@contextlib.contextmanager
def patched(name, *args, **kwargs):
    """在每一个定义了 `name` 的模块上打同一个补丁。

    关键是**同一个 mock 对象**：早先的实现给每个模块各打一个独立的 MagicMock，
    于是 `with patched("_api_get") as get: get.return_value.json.return_value = {...}`
    只配置了门面那一个，而真正被调用的是 `spider.fallback` 里那个——它返回一个
    没配过的 MagicMock，测试于是挂在 `re.search(..., <MagicMock>)` 上，看起来像
    「实现坏了」。所以先建一个，再把它铺到所有模块。
    """
    targets = [module for module in MODULES if hasattr(module, name)]
    if not targets:
        raise AssertionError(f"没有任何模块定义 {name!r}；补丁打不上去，测试等于没测")
    primary = mock.patch.object(targets[0], name, *args, **kwargs)
    with primary as shared:
        with contextlib.ExitStack() as stack:
            for module in targets[1:]:
                stack.enter_context(mock.patch.object(module, name, shared))
            yield shared


def patch_targets(name):
    """`name` 会被补到哪些模块上——给「这条测试到底在测谁」的断言用。"""
    return tuple(module.__name__ for module in MODULES if hasattr(module, name))
