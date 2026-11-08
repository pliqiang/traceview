"""把 ``rebuild/extension/`` 打成**预配置**的扩展包，供部署后分发。

为什么需要这一层：扩展的 popup 里有一行 ``DEFAULT_SERVER``。源码里它是
``http://127.0.0.1:9411``（本机开发正确），但服务一旦部署到别的地址，
每个使用者装完扩展还得**手填平台地址**——而这恰恰是最容易填错的一步
（少个端口、用 localhost 而服务器在别的机器、混用 http/https）。

所以下载包里的这一行在这里被改写成"你正在访问的这个地址"，装完即用。
改写发生在**请求时**而不是构建时：同一个仓库可以被部署到任意地址，
不需要为每个环境产一份构建产物。

顺带一个安全点：打包时**排除** ``*.pem`` / ``*.crx``。手工打包扩展会在
目录里留私钥，把它打进下载包等于把扩展的身份发给了所有人。
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from pathlib import Path

#: ``rebuild/traceview/api/services_extension.py`` → ``rebuild/extension``
EXT_DIR = Path(__file__).resolve().parents[2] / "extension"

#: 只改这一行，不做通用文本替换（别的地方出现 127.0.0.1 也不该被动）。
_DEFAULT_SERVER = re.compile(r'^const DEFAULT_SERVER = "[^"]*";$', re.MULTILINE)

#: 不进包的路径片段：私钥、已签名包、系统垃圾文件。
_SKIP_SUFFIX = (".pem", ".crx", ".zip")
_SKIP_NAMES = {".DS_Store", "Thumbs.db"}

#: zip 内固定时间戳 —— 同样的文件 + 同样的 server 产出**同样的字节**，
#: 这样字节数/ETag 才有意义（否则每次请求都是"新"包）。
_ZIP_TIME = (2020, 1, 1, 0, 0, 0)

_CACHE: dict[tuple[int, str], bytes] = {}
_CACHE_MAX = 8


class ExtensionPackError(RuntimeError):
    """扩展目录缺失或内容不符合预期 —— 明确报错，不发出一个坏包。"""


def _iter_files(root: Path) -> list[Path]:
    out: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if "__pycache__" in path.parts:
            continue
        if path.name in _SKIP_NAMES or path.name.startswith("."):
            continue
        if path.suffix.lower() in _SKIP_SUFFIX:
            continue
        out.append(path)
    return out


def _read_manifest(root: Path) -> dict:
    try:
        return json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ExtensionPackError(f"扩展目录缺少 manifest.json：{root}") from exc
    except json.JSONDecodeError as exc:
        raise ExtensionPackError(f"manifest.json 不是合法 JSON：{exc}") from exc


def version() -> str:
    """扩展版本号（取自 manifest，不在这里另记一份）。"""
    return str(_read_manifest(EXT_DIR).get("version") or "0")


def available() -> tuple[bool, str]:
    """``(能否打包, 不能的原因)``。部署时没带 ``extension/`` 目录是常见情况。"""
    if not EXT_DIR.is_dir():
        return False, f"服务端未附带扩展目录：{EXT_DIR}"
    try:
        _read_manifest(EXT_DIR)
    except ExtensionPackError as exc:
        return False, str(exc)
    if not _iter_files(EXT_DIR):
        return False, "扩展目录是空的"
    return True, ""


def _rewrite(source: str, server: str) -> str:
    """把 popup.js 里的默认平台地址换成实际部署地址。"""
    if not _DEFAULT_SERVER.search(source):
        # 常量被改名/改写时**不能静默放过**：那会发出去一个仍指向 127.0.0.1
        # 的包，使用者装完连不上，而且没有任何提示。
        raise ExtensionPackError(
            'popup.js 里找不到 `const DEFAULT_SERVER = "...";`，'
            "无法预填平台地址（改了这个常量就要同步改这里）"
        )
    return _DEFAULT_SERVER.sub(f'const DEFAULT_SERVER = "{server}";', source, count=1)


def _install_note(server: str, ver: str) -> str:
    """装进 zip 的一份最短说明：用户解压后**就在眼前**，不用回去翻网页。"""
    return f"""Trace 录制扩展 v{ver}（已为 {server} 预配置）

1. Chrome 打开 chrome://extensions
2. 右上角打开「开发者模式」
3. 点「加载已解压的扩展程序」，选中**本文件所在的整个目录**
   （选目录，不是选这个 txt；要有 manifest.json 的那一层）
4. 在要录的页面上点扩展图标 → 「开始录制」
   平台地址已预填为 {server}，不用改

注意：
- 开发者模式不要关掉，关掉后 Chrome 会禁用未打包扩展。
- 接口只记方法/状态/耗时，**不记响应正文**（那需要调试器权限）。
- 要换平台地址：在 popup 里改「平台地址」并回车即可。
"""


def _build(root: Path, server: str) -> bytes:
    files = _iter_files(root)
    if not files:
        raise ExtensionPackError(f"扩展目录是空的：{root}")
    ver = str(_read_manifest(root).get("version") or "0")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in files:
            rel = path.relative_to(root).as_posix()
            data = path.read_bytes()
            if rel == "popup.js":
                data = _rewrite(data.decode("utf-8"), server).encode("utf-8")
            info = zipfile.ZipInfo(rel, date_time=_ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, data)
        # 说明文件放最后，但仍属于同一个 zip（顺序不影响解压）
        info = zipfile.ZipInfo("安装说明.txt", date_time=_ZIP_TIME)
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = 0o644 << 16
        zf.writestr(info, _install_note(server, ver).encode("utf-8"))
    return buf.getvalue()


def _stamp(root: Path) -> int:
    """目录指纹：任一文件变动就让缓存失效（含新增/删除）。"""
    newest = 0
    for path in _iter_files(root):
        newest = max(newest, path.stat().st_mtime_ns, path.stat().st_size)
    return newest


def build_zip(server: str) -> bytes:
    """产出预配置的扩展 zip（按 ``(目录指纹, server)`` 缓存）。"""
    ok, reason = available()
    if not ok:
        raise ExtensionPackError(reason)
    key = (_stamp(EXT_DIR), server)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached
    data = _build(EXT_DIR, server)
    if len(_CACHE) >= _CACHE_MAX:
        _CACHE.clear()
    _CACHE[key] = data
    return data


def describe(server: str) -> dict:
    """给前端的信息卡用：能不能下载、多大、预填成什么地址。"""
    ok, reason = available()
    if not ok:
        return {"available": False, "reason": reason, "server": server}
    files = _iter_files(EXT_DIR)
    data = build_zip(server)
    return {
        "available": True,
        "reason": "",
        "version": str(_read_manifest(EXT_DIR).get("version") or "0"),
        "server": server,
        "files": len(files),
        "source_bytes": sum(p.stat().st_size for p in files),
        "zip_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest()[:16],
    }


__all__ = [
    "EXT_DIR",
    "ExtensionPackError",
    "available",
    "build_zip",
    "describe",
    "version",
]
