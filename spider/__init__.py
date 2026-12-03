"""scholarspider 的内部模块。

入口仍然是仓库根下的 ``academic_spider.py``：它 import 这些模块并把名字再导出，
所以 ``import academic_spider as spider; spider.extract_wanfang`` 这类用法（以及
诊断脚本、verify-*.ps1、web/server.py 起的子进程）都不受影响。
"""

# 版本只有这一处。pyproject 用 [tool.setuptools.dynamic] 从这里读，CLI 的
# --version 也读它——「包装的是 0.2.0、程序自称 0.1.0」是发布时最容易发生的
# 那种错，而它不会报错，只会让报障的人说不清自己装的是哪版。
#
# 放在 __init__ 而不是 academic_spider.py 里，是因为 setuptools 要 import 这个
# 模块来取值，而 academic_spider 一被 import 就要拉 Selenium——构建环境里未必装了。
__version__ = "0.1.0"
