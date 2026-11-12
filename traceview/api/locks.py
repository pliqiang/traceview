"""按 ``page_key`` 的进程内互斥锁 —— **唯一来源**。

为什么单独一个模块
==================

``services_pages`` 顶层 ``from traceview.api import services_locators,
services_regions``（它要读两个真身文件重算计数），所以锁不能住在
``services_pages`` 里 —— ``services_locators`` / ``services_regions`` 反过来
去那儿取锁就是**循环 import**。

放 ``api/`` 同层不引入新的依赖方向：``tests/test_layers.py`` 的
``ALLOWED["api"]`` 本来就含 ``"api"``，矩阵一行都不用动。

``services_pages`` 保留薄别名 ``page_lock``（``from traceview.api.locks
import page_lock``），因为 ``__all__`` 与 ``docs/dom-regions.md`` 都按
``services_pages.page_lock`` 引用它 —— 别名是为这两处留的，别改调用方。

★ 为什么是 ``RLock`` 而不是 ``Lock``
===================================

这不是保守，是必须：``services_regions.save_regions`` 持锁之后会调
``services_locators.orphan_regions``（删块要把标注标成"失去容器"），
而后者按"写路径都要加锁"的约定也要取**同一把**锁。用普通 ``Lock``
就是同线程自死锁 —— 直接卡死一个请求，且没有异常、没有日志，只有超时。

``RLock`` 让这段嵌套读改写仍然整体串行（别的线程进不来），同时不自我阻塞。

★ 这是一期方案：**多 worker 部署仍是 last-write-wins**
====================================================

``threading.RLock`` 只在单进程内成立。跨进程的正确解是换存储（SQLite 事务
或真正的文件锁库），不是在这里加一层"看起来很安全"的文件锁 —— 那样只会
把"并发写丢数据"变成"并发写随机超时"，两者都错，但后者更难查。

这一点写进 README 的部署说明与 ``mcp-pages.md`` §7：**假装有跨进程锁比
没有更糟**。
"""
from __future__ import annotations

import threading

#: ``page_key`` → 那把锁。键是页面，不是"页面的一部分"：一份 ``regions.json``
#: 和一份 ``locators.json`` 属于同一个逻辑资产，必须共用一把锁才能保证
#: "读 → 算 → 整份覆盖"不被交叉覆盖。
_LOCKS: dict[str, threading.RLock] = {}

#: 造锁的守卫。只在**第一次**见到某个 page_key 时用到，但必须存在：
#: 两个线程同时第一次访问同一页时，没有它就会造出两把不同的锁，
#: 于是"同一页互斥"当场失效，而且只在那一次并发里失效 —— 是最难复现的一类 bug。
_LOCKS_GUARD = threading.Lock()


def page_lock(page_key: str) -> threading.RLock:
    """取``page_key``那把锁（不存在就造，之后一直是同一把）。

    使用方式一律是 ``with page_lock(page_key):`` 包住**整段读改写**，
    不是只包住最后那次写 —— 只锁写等于白锁：两个线程会读到同一份旧数据，
    然后依次把各自的结果覆盖上去，最终只留下后写的那个。

    ``RLock`` 允许同线程重入（见模块头：``save_regions`` → ``orphan_regions``
    是真实存在的嵌套链）。
    """
    with _LOCKS_GUARD:
        lock = _LOCKS.get(page_key)
        if lock is None:
            lock = threading.RLock()
            _LOCKS[page_key] = lock
        return lock


def reset_locks() -> None:
    """清空锁表。**仅供测试**。

    唯一用途是让"造锁"这件事在用例之间可复现。正常路径上锁一旦造出来
    就一直存在 —— 释放它没有好处（下一毫秒又会被同一页要回去），
    反而在"释放的一瞬间别人造了新的"时重新引入两把锁的问题。
    """
    with _LOCKS_GUARD:
        _LOCKS.clear()


__all__ = ["page_lock", "reset_locks"]
