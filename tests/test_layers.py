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
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "traceview"
_LEAVES = {"model", "settings"}

ALLOWED: dict[str, set[str]] = {
    "api": {"api", "view", "store", "parse", *_LEAVES},
    "view": {"view", "store", *_LEAVES},
    "store": {"store", *_LEAVES},
    "parse": {"parse", *_LEAVES},
    "": {"api", "view", "store", "parse", *_LEAVES},   # 顶层 __init__/app
}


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


def test_dependency_matrix():
    violations: list[str] = []
    for path in _iter_modules():
        if _is_entry_point(path):
            continue
        layer = _layer_of(path)
        allowed = ALLOWED.get(layer, set()) | {"__root__"}
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for target in _imports(tree):
            if target not in allowed:
                violations.append(f"{path.relative_to(ROOT)}: {layer} → {target}")
    assert not violations, (
        "依赖方向违规（api→view→store→model，parse→model，settings/model 为共享叶子）:\n  "
        + "\n  ".join(violations)
    )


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
    violations = [
        str(p.relative_to(ROOT))
        for p in (ROOT / "store").rglob("*.py")
        if {"view", "parse"} & set(_imports(ast.parse(p.read_text(encoding="utf-8"))))
    ]
    assert not violations, f"store 层 import 了上层: {violations}"
