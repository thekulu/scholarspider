"""让 tests/ 自己成为可导入路径。

`tests/` 不是一个包（没有 `__init__.py`），所以 `import patch_helpers` 默认找不到。
以前每个需要夹具的文件都在自己开头手写一句
`sys.path.insert(0, str(Path(__file__).resolve().parent))`——三处重复、漏一处就
ImportError，而且报错发生在收集阶段，看起来像「测试坏了」而不是「路径没加」。
conftest.py 由 pytest 在导入任何测试模块之前加载，放这里只需要一次。
"""

import sys
from pathlib import Path

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)
