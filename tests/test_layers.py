"""★ 依赖方向矩阵守卫。

这是本包**唯一**的架构约束，必须可执行——否则半年后没人记得
"view 不能 import parse"这条规矩是怎么来的。

矩阵（允许）:
    api    → view, store, parse, model, settings
    view   → store, model, settings
    store  → model, settings
    parse  → model, settings
    model  → （无）
    settings → （无）

两个刻意例外，都不是"放宽"，而是分类正确：
- ``settings`` 是**共享叶子**（只读环境变量，无业务状态、无反向依赖），
  与 ``model`` 同级。若不让任何层 import 它，配置就没有消费者。
- ``parse/__main__.py`` 是**命令行入口**（消费方，地位同 ``api``），
  它需要 parse + store 才能跑通"解析并落盘"。它不是 parse 层的实现。

★ 回归（2026-11-13）：本文件曾经 ``parents[2]`` 指向**不存在的目录**
  （``D:/PyProject/ai/trace_mcp_v2/traceview``），于是 ``rglob`` 扫到 0 个模块，
  4 个测试全绿但什么都没检查 —— 而 §12 / §13 把"test_layers 全绿"写成验收项，
  那个绿是假的。现在 :func:`test_root_actually_scans_modules` 直接盯住这一点。
"""
from __future__ import annotations

import ast
from pathlib import Path

#: ★ tests/test_layers.py 在 ``rebuild/tests/`` 下：parents[0]=tests，
#:   parents[1]=rebuild。曾误写成 parents[2]（=仓库根），那里没有 traceview/。
ROOT = Path(__file__).resolve().parents[1] / "traceview"
_LEAVES = {"model", "settings"}

ALLOWED: dict[str, set[str]] = {
    "api": {"api", "view", "store", "parse", *_LEAVES},
    "view": {"view", "store", *_LEAVES},
    "store": {"store", *_LEAVES},
    "parse": {"parse", *_LEAVES},
    "": {"api", "view", "store", "parse", *_LEAVES},   # 顶层 __init__/app
}

#: **既存违规的精确豁免**（文件相对 ROOT, 目标层）。
#:
#: ★ 2026-11-13 已清零：原先的三处既存违规通过一次**分类修正**独立重构掉了
#:   （见 commit 说明）：
#:   - ``parse/resources.py → store``：``read_css_bundle`` 改为收已打开的
#:     ``ZipFile`` 句柄，删掉惰性 import ``store.layout`` 的 ``_raw_zip_path``。
#:     parse 层不再知道数据存在磁盘哪里。
#:   - ``store/resource_index.py → parse``（两处）：该模块做的是"打开 zip →
#:     调解析纯函数 → 读写缓存"的**编排**，不是数据访问；移到
#:     ``api/services_resource_index.py``（ALLOWED["api"] 含 parse + store），
#:     ``store/`` 不再有这个分类错误的文件。
#:
#:   现在是空集，且 :func:`test_exemption_ledger_is_exact` 要求**真实违规集
#:   也是空**（``test_dependency_matrix`` 报红即新增违规）。留着这个空集是
#:   为了让"往里加东西"变成一个显式的、会被 review 看见的动作，而不是
#:   悄悄删掉守卫。
KNOWN_VIOLATIONS: set[tuple[str, str]] = set()


def _layer_of(path: Path) -> str:
    rel = path.relative_to(ROOT)
    return rel.parts[0] if len(rel.parts) > 1 else ""


def _iter_modules():
    for path in ROOT.rglob("*.py"):
        yield path


def _is_entry_point(path: Path) -> bool:
    """应用入口 / 命令行入口：消费方，允许跨层编排（与 api 同地位）。"""
    return path.name in {"__main__.py", "app.py"}


def _imports(tree: ast.AST) -> list[str]:
    out: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module == "traceview":
                out.append("__root__")
            elif node.module.startswith("traceview."):
                out.append(node.module.split(".")[1])
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("traceview."):
                    out.append(alias.name.split(".")[1])
    return out


def _violations() -> set[tuple[str, str]]:
    """当前代码里所有 (文件, 目标层) 违规对。**去重**成集合便于与豁免集比对。"""
    out: set[tuple[str, str]] = set()
    for path in _iter_modules():
        if _is_entry_point(path):
            continue
        layer = _layer_of(path)
        allowed = ALLOWED.get(layer, set()) | {"__root__"}
        rel = str(path.relative_to(ROOT)).replace("\\", "/")
        for target in _imports(ast.parse(path.read_text(encoding="utf-8"))):
            if target not in allowed:
                out.add((rel, target))
    return out


def test_root_actually_scans_modules():
    """★ 守卫必须真的在扫描 —— 防止"空跑绿"复发（这次的 bug 本身）。"""
    assert ROOT.is_dir(), f"ROOT 指错了：{ROOT}"
    modules = list(_iter_modules())
    assert len(modules) >= 50, f"只扫到 {len(modules)} 个模块，ROOT 可能又指错了"


def test_dependency_matrix():
    """**零违规**。豁免台账已清空，任何一项出现都必须修代码而不是加豁免。"""
    violations = _violations() - KNOWN_VIOLATIONS
    assert not violations, (
        "依赖方向违规（api→view→store→model，parse→model，settings/model 为共享叶子）:\n  "
        + "\n  ".join(f"{f}: {t}" for f, t in sorted(violations))
    )


def test_exemption_ledger_is_exact():
    """豁免集必须**恰好**等于真实违规：不许多、不许过期。

    - 豁免里有但代码里已没有 → 有人修好了旧债却没删豁免，留着会变成
      "以后可以在这里塞违规"的永久后门；
    - 代码里有但豁免里没有 → 由 ``test_dependency_matrix`` 报红（防新增）。

    ★ 零违规时这条**不能**靠"实际违规集非空"来防空跑 —— 那样重构完
      反而会红。改为直接断言守卫扫到了足够多的模块，把"空跑"这个
      风险交给 :func:`test_root_actually_scans_modules`，各管一件事。
    """
    actual = _violations()
    stale = KNOWN_VIOLATIONS - actual
    assert not stale, (
        "以下豁免已过期（违规不再存在，请从 KNOWN_VIOLATIONS 删除）:\n  "
        + "\n  ".join(f"{f}: {t}" for f, t in sorted(stale))
    )
    assert KNOWN_VIOLATIONS == actual, "豁免集与真实违规不一致"
    assert ROOT.is_dir() and len(list(_iter_modules())) >= 50, "守卫可能又空跑了"


def test_no_module_imports_api():
    """任何非 api 模块不得 import api（反向依赖更隐蔽）。"""
    violations = [
        str(p.relative_to(ROOT))
        for p in _iter_modules()
        if _layer_of(p) != "api"
        and not _is_entry_point(p)
        and "api" in _imports(ast.parse(p.read_text(encoding="utf-8")))
    ]
    assert not violations, f"非 api 模块 import 了 api: {violations}"


def test_view_does_not_import_parse():
    """★ 最关键的一条：读取路径不该重新解析 zip。

    view→parse 一旦成立，"解析只在导入时发生"这个前提就破了，
    后面所有性能假设（读路径无 zlib/无整文件扫描）都不再成立。
    """
    violations = [
        str(p.relative_to(ROOT))
        for p in (ROOT / "view").rglob("*.py")
        if "parse" in _imports(ast.parse(p.read_text(encoding="utf-8")))
    ]
    assert not violations, f"view 层 import 了 parse: {violations}"


def test_store_does_not_import_view_or_parse():
    """store 不得反向依赖上层（``store/__init__.py`` 文件头的硬约束）。

    2026-11-13 起零豁免：原先的 ``resource_index → parse`` 已通过把该模块
    移到 api 层（分类修正）消除，不再是"承认旧债"。
    """
    violations = [
        str(p.relative_to(ROOT)).replace("\\", "/")
        for p in (ROOT / "store").rglob("*.py")
        if {"view", "parse"} & set(_imports(ast.parse(p.read_text(encoding="utf-8"))))
    ]
    assert not violations, f"store 层 import 了上层: {violations}"
