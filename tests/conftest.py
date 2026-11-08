"""让 rebuild 的测试在**任何** rootdir 下都能 import 到 ``traceview`` 与 ``fixtures``。

为什么需要：这些测试既可能从 ``rebuild/`` 运行（``rebuild/pytest.ini`` 的
``pythonpath=.`` 生效），也可能被仓库根的 pytest 顺手收集到（根配置无
``testpaths`` 限制）。两种情况下 ``sys.path`` 不同，而测试不该依赖调用方式。

刻意**不建** ``rebuild/tests/__init__.py``：那会让 ``import tests`` 解析到
``rebuild/tests``，抢走仓库根 ``tests.arch`` 的包名，导致旧项目 1777 个测试
整片报 ModuleNotFoundError（实测踩过）。
"""
from __future__ import annotations

import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_REBUILD = _HERE.parent

for _p in (str(_REBUILD), str(_HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)
