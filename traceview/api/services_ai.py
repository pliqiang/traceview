"""AI 定位分析的内核（``api/services_ai.py``，§4 / §5 / §6）。

一句话（§1.1）：**AI 的输出不是一段文字，是一次「写入提案」**。
所以本模块是唯一内核，对外只有 HTTP + 后台 job 两个入口，MCP 工具面一行不改。

```
analyze_step(trace_id, action_key) → proposal
    1. build_evidence()   组装事实包（§5.1，≤12KB）
    2. provider.chat()    调模型（§8）
    3. validate()         pydantic 强校验（§5.2）
    4. verify()           TreeCache.resolve 复核命中数（§5.2 第二层）
    5. store              落 proposals/1（§10，经 services_proposals）
```

★ 格式强制有**两半**（§2 补）：schema 说"必须是什么形状"，提示词说
  "什么情况下该说不知道"。把字段含义写进提示词就有两份定义；把
  "答不出就返回 none"只写进 schema，模型会去猜一个形状合法的答案。

D5 的三条硬限制在这里落地：
- 最大 3 轮（实现为：正常 1 次 + 回灌最多 1 次 = 最多 2 次 provider 调用）
- schema 失败回灌 **1 次**，再失败直接 ``invalid_output``
- 失败重试 **不重试**（重试会让模型"为了过校验"编造 selector）

★ 为什么不用 MCP 的 ``_signature_from_schema`` 反推桥（§11.1）：
  那层桥连 array 分支都没有。provider 侧本来就没有这层桥，用 pydantic
  模型显式定义一次最直接。

方向性取舍（用户 2026-11-13 裁决，见 docs 文档维护约定）：
- ``selector`` / ``container`` 限长 **500**（与 ``services_locators._clean_item``
  对齐，而不是 §5.2 原稿的 1000 —— 那里会造出"schema 合法但 merge 必失败"的提案）
- ``members`` 上限 **128**（``MAX_PER_COLLECT``），同样避免合法提案在最后一步被拒
- ``kind=region`` 一期按 §10.2 统一写 ``locators/2``，不写 ``regions/2``
  （§2 与 §10.2 的张力在文档里记录）
"""
from __future__ import annotations

import json
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field, ValidationError, model_validator

from traceview.api import serializers, services, services_proposals
from traceview.api import services_ai_provider as provider_mod
from traceview.api import services_fingerprint
from traceview.api import services_materialize
from traceview.settings import get_settings
from traceview.store import ai_registry, index_db, layout
from traceview.model import NotFound

#: 与 ``services_locators`` 的落盘限制对齐（见模块头的方向性取舍）。
MAX_SELECTOR = 500
MAX_MEMBERS = 128
MAX_WHY = 400
MAX_TEXT = 200

#: evidence 预算（D5）。12KB 落在 ``_MCP_BODY_LIMIT``(8KB) 与
#: ``_MCP_BODY_LIMIT_MAX``(256KB) 之间。
EVIDENCE_BUDGET = 12 * 1024

#: 三类负向（§9.1 错误表）。写成独立异常，让 routes_ai 能精确映射状态码。
class AIError(Exception):
    """``error`` 是给前端的机器码，``detail`` 是人可读原因。"""

    def __init__(self, error: str, detail: str, *, status: int = 422, raw: str = ""):
        super().__init__(detail)
        self.error = error
        self.detail = detail
        self.status = status
        self.raw = raw


def _no_archive() -> AIError:
    return AIError("no_archive", "这一步还没有任何归档，请先归档一屏再分析", status=409)


def _ai_disabled(reason: str) -> AIError:
    return AIError("ai_disabled", reason, status=503)


def _invalid_output(detail: str, raw: str) -> AIError:
    return AIError("invalid_output", detail, status=422, raw=raw)


def _upstream_error(result: provider_mod.ChatResult) -> AIError:
    """provider 失败 → ``AIError``。

    ★ ``bad_request`` 单独映射成 **422 + ai_config_error**，不是 502：
      它表示"我们的请求不被接受"（schema 不合 strict、model 名错、
      base_url 路径错），重试不会成功，用户该去改配置而不是稍后再试。
      沿用 502 会让人一直重试同一个必然失败的操作（§8.3 只把 5xx 定为上游）。
    """
    if result.error_kind == "bad_request":
        return AIError(
            "ai_config_error",
            result.error or "模型服务拒绝了这次请求（检查配置，重试无效）",
            status=422,
        )
    return AIError("upstream_error", result.error or "模型调用失败", status=502)


# ---------------------------------------------------------------------------
# §5.2 proposal（强校验）
# ---------------------------------------------------------------------------


class Member(BaseModel):
    selector: str = Field(min_length=1, max_length=MAX_SELECTOR)
    text: str = Field(default="", max_length=MAX_TEXT)


class Proposal(BaseModel):
    """AI 输出的唯一契约。**提示词不讲字段含义**（§6.1 原则 1）。"""

    kind: Literal["single", "multi", "region", "none"]
    selector: str = Field(default="", max_length=MAX_SELECTOR)
    members: list[Member] = Field(default_factory=list, max_length=MAX_MEMBERS)
    container: str = Field(default="", max_length=MAX_SELECTOR)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    why: str = Field(min_length=1, max_length=MAX_WHY)
    unknown: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _coherent(self):
        """kind 与其他字段的组合约束 —— "单/多元素区分"的强制点（§5.2）。"""
        if self.kind in ("single", "none") and self.members:
            raise ValueError("kind=single/none 时 members 必须为空")
        if self.kind != "none" and not self.selector:
            raise ValueError(f"kind={self.kind} 必须给 selector")
        if self.kind == "multi":
            if not self.members:
                raise ValueError("kind=multi 必须给非空 members")
            if not self.container:
                raise ValueError("kind=multi 必须给 container（共同父容器）")
        if self.kind == "region" and not self.container:
            raise ValueError("kind=region 必须给 container")
        return self


def proposal_schema() -> dict:
    """交给 provider 的 JSON Schema（§8.2：两家都要能表达"给定 schema"）。

    ★ 这是**通用** schema（Anthropic 的 ``input_schema`` 直接用它）。
      OpenAI 的 strict structured outputs 有更硬的约束，由
      ``services_ai_provider.to_strict_schema`` 在发送前转换。
    """
    return Proposal.model_json_schema()


# ---------------------------------------------------------------------------
# §6 提示词三件套（逐字落地，模块级常量）
# ---------------------------------------------------------------------------


SYSTEM_PROMPT = """你是 Web 元素定位分析器。你的唯一产出是一次「定位提案」，不是解释、不是操作建议、
不是修复方案。

## 你会收到
一份 evidence JSON，包含：
- action：这一步的动作（method / selector / 点击坐标 / error）
- target：确定性规则算出的目标元素，含命中层（L1/L2/L2b）与失败原因
- elements：那一刻页面上的元素清单，每个带唯一 sel
- fingerprints：这条老定位相对上一屏发生了什么变化
- logs：Playwright 定位过程的日志
- unknown：**显式声明"我们不知道什么"** 的列表

## 你要做的
在 elements 里找出"这一步真正操作的那个元素"，给它一条能在浏览器直接求值的 CSS selector。

## 硬性规则

1. selector 必须**逐字来自** evidence。elements[].sel 与 target.sel 可以直接抄。
   不要自己拼接、不要改写、不要"优化得更短"。
   理由：服务端会用这条 selector 在归档 DOM 上求值并核对命中数。你改写过但语义
   等价的 selector 大概率还有效；一旦不等价，复核会把它标成 multi/miss，审批人
   就得多花一次时间判断——而你本来可以直接抄一条已经验证过的。

2. 如果 evidence 里确实没有能用的 selector（unknown 含 no_selector / not_found /
   xpath_unsupported），返回 kind="none"，在 why 里写清缺什么。
   **不要编一条看起来合理的 selector。** 答不出是可接受的结果；编一个会让审批人
   以为你找到了。

3. kind 的语义：
   - single：就一个元素
   - multi：一组同类元素（列表行、菜单项、表格列）。必须给非空 members[] 和非空 container
   - region：一整块区域（导航栏、侧边栏、弹层）。container 必填
   - none：答不出来

4. **禁止用纯位置定位**。`:nth-child(N)` / `>> nth=N` 只能表达"第几个"，
   不能表达"是哪个"。如果唯一能给出的 selector 只有位置，请在 why 里明说
   "这条只能靠位置，页面顺序一变就失效"，并把 confidence 压到 0.3 以下。
   理由：实测 75 条真实标注里有 4 条（12%）"求值成功但指错了元素"，全部是位置型。

5. confidence 只用于给人排序，不参与任何自动决策。不要为了显得有用而抬高它；
   拿不准就给低值——这不会让提案被丢掉。

6. 如果这次附了一张截图：它只能用来**消歧**（确认是哪一个、看出这是哪种控件），
   不能用来**产出** selector。像素里没有 CSS。若图上能看出位置但 evidence 里没有
   对应元素，仍然返回 kind="none"，并在 why 里写"图上看得到，但 evidence 里没有
   对应元素"。

7. why 一句话，说清"你凭什么认为是这个元素"。必须引用 evidence 里的具体事实
   （文本、属性、坐标、指纹、日志）。不要写"根据页面结构分析"这种没有信息量的话。

## 输出
调用 propose_locator 工具提交。不要输出任何工具调用之外的文字。"""


USER_PROMPT = """任务：为 trace={trace_id} 的 action={action_key} 找定位。

<evidence>
{evidence_json}
</evidence>

注意：evidence.elements 已按「可定位性」排序并可能被截断（见 elements_truncated）。
如果你要找的元素不在其中，返回 kind="none" 并说明。"""


RETRY_PROMPT = """你上一次的输出没通过校验：

<error>
{pydantic_error}
</error>

<your_output>
{raw}
</your_output>

请只修正上述问题，重新调用 propose_locator。注意：
- 如果你给了一个 evidence 里不存在的 selector，请改回逐字引用；
- 如果你答不出来却编了 selector，请改成 kind="none"。
不要为了通过校验而换一个看起来更像的答案。"""


# ---------------------------------------------------------------------------
# §5.1 evidence
# ---------------------------------------------------------------------------


def _locatable(element: dict) -> int:
    """可定位性打分（§5.1 截断顺序 1）：有文本 / id/name/aria/placeholder 优先。

    实测 272 元素里只有 47% 可定位，先丢不可定位的那些。
    """
    score = 0
    if str(element.get("text") or "").strip():
        score += 2
    attrs = element.get("attrs") or {}
    if isinstance(attrs, dict):
        for key in ("id", "name", "aria-label", "placeholder"):
            if str(attrs.get(key) or "").strip():
                score += 1
    return score


def find_archive(trace_id: int, action_key: str, archive_key: str = "") -> dict:
    """找该 action 的归档 manifest。空 ``archive_key`` = 最新一份（§9.1）。

    ★ 归档本来没有表，manifest 里存了 ``source_trace_id`` /
      ``source_action_key``，直接扫目录即可，不引入第二份索引。
    """
    if archive_key:
        m = services_materialize.read_manifest(archive_key)
        if m is None:
            raise NotFound(f"归档 {archive_key} 不存在")
        return m
    for m in reversed(services_materialize.list_archives()):
        if (int(m.get("source_trace_id") or -1) == trace_id
                and str(m.get("source_action_key") or "") == action_key):
            return m
    raise _no_archive()


def build_evidence(
    trace_id: int, action_key: str, archive_key: str = "", *, manifest: dict | None = None
) -> tuple[dict, list[str]]:
    """组装 evidence（§5.1，≤12KB），返回 ``(evidence, warnings)``。

    ★ 只喂**服务端能独立验证的事实**：冻结视图的 ``sel``、DB 里的 log、
      归档 DOM 上算出的指纹。前端 ``locatorCandidates()`` 是采集那一刻活 DOM
      的产物，与冻结视图 selector 实测命中 0 条（§5.1(a)），不参与。

    ``unknown[]`` 是契约不是备注（D4）：把"没数据"和"解析不了"分开写，
    否则调用方会误以为"换个问法就能问到答案"。

    ``manifest`` 可由 :func:`analyze_step` 传入，避免同一份归档被解析两次。
    """
    # 实体校验：trace / action 不存在 → NotFound（§9.1 404）
    index_db.get_trace(trace_id)
    action = index_db.get_action(trace_id, action_key)
    if action is None:
        raise NotFound(f"action {action_key} 不存在")

    if manifest is None:
        manifest = find_archive(trace_id, action_key, archive_key)
    ak = str(manifest.get("archive_key") or "")

    frames = index_db.list_frames(trace_id)
    # §5.1 phase_hint：目标元素主要在 after；无 after 时取 input。
    # resolve_ref 在 action 存在时会兜到"主帧最后一个 after / 任意快照"，
    # 所以这里显式按优先级挑，而不是把 phase 直接丢给它。
    phase = "after"
    ref = services.ref_for_phase(trace_id, action, phase)
    if ref is None:
        ref = services.ref_for_phase(trace_id, action, "input")
        phase = "input"
    if ref is None:
        ref = services.resolve_ref(trace_id, frames, "", -1, action, "after")
        phase = str(getattr(ref, "phase", "") or "after")
    view = services.build_view(
        trace_id=trace_id, ref=ref, frames=frames, action=action,
        mode="lite", include_children=True,
    )
    vd = serializers.view_to_dict(view)

    warnings: list[str] = []
    unknown: list[str] = []

    target = vd.get("target") or {}
    if not target.get("found"):
        reason = str(target.get("reason") or "")
        if reason in ("no_selector", "xpath_unsupported", "not_found"):
            unknown.append(reason)
        elif reason:
            unknown.append(reason)
    # 冻结视图的元素没有 rect/bbox（附录 A），几何天然缺失
    unknown.append("no_geometry")
    for fr in (vd.get("frames") or []):
        if fr.get("selected_by") == "skipped":
            unknown.append("iframe_target_not_merged")
            break

    # elements[]：按可定位性排序，超预算时从尾部砍
    elements = list(vd.get("elements") or [])
    total = len(elements)
    elements.sort(key=_locatable, reverse=True)

    # logs：只取 5 条；保留最早的"尝试匹配"，丢重复的"重试"（§5.1(c)）
    logs = [
        str(r.get("message") or "")
        for r in index_db.list_events(trace_id, kind="log", limit=5)
        if str(r.get("message") or "").strip()
    ]

    # fingerprints：只留 status != "same" 的（§5.1 截断顺序 3）
    fingerprints = _fingerprints(ak, target, unknown)

    evidence: dict[str, Any] = {
        "trace_id": trace_id,
        "action_key": action_key,
        "phase_hint": phase,
        # ★ §7.5 坑 2 需要"该快照的 viewport.w"来把 CSS 像素的点击点换算到
        #   帧像素。这是 lite 视图里现成的事实，放进 evidence 让 vision 层
        #   不必反向去查归档 manifest（那个尺寸和帧像素尺寸不是一回事）。
        #   实现期对 §5.1 契约的唯一增补，见文档 §7.5 的修订说明。
        "viewport": vd.get("viewport"),
        "action": vd.get("action"),
        "target": target,
        "elements": elements,
        "elements_truncated": {"total": total, "returned": len(elements)},
        "fingerprints": fingerprints,
        "logs": logs,
        "shot": None,               # §7.4 默认 L0；P2-6 的 vision 负责填
        "unknown": unknown,
    }

    # 超预算：按 §5.1 的顺序截断，保持合法 JSON（结构替换，不是文本切片）
    evidence, warnings = _trim(evidence, warnings)
    return evidence, warnings


def _fingerprints(archive_key: str, target: dict, unknown: list[str]) -> list[dict]:
    """给目标 selector 算指纹比对（§5.1）。拿不到就报 ``no_fingerprint``。

    ★ 指纹是**增值信息**（``services_fingerprint`` 文件头）：算不出来只报
      unknown，不让整个分析失败。
    """
    sel = str(target.get("sel") or "").strip()
    if not sel or not archive_key:
        unknown.append("no_fingerprint")
        return []
    try:
        from traceview.view import fingerprint as fp_mod

        current = services_fingerprint.build(archive_key, sel)
        if current is None:
            unknown.append("no_fingerprint")
            return []
        stored = _stored_fingerprint(sel)
        diff = fp_mod.compare(stored, current)
        out = diff.as_dict()
        if out.get("status") == "same":
            return []
        return [{"selector": sel, **out}]
    except Exception:  # noqa: BLE001
        unknown.append("no_fingerprint")
        return []


def _stored_fingerprint(selector: str) -> dict | None:
    """从页面级 locators/2 里找该 selector 的存量指纹。"""
    try:
        from traceview.api import services_locators

        for page in layout.pages_root().glob("*"):
            if not page.is_dir():
                continue
            for loc in services_locators.read_locators(page.name).get("locators") or []:
                if loc.get("selector") == selector and loc.get("fingerprint"):
                    return loc["fingerprint"]
    except Exception:  # noqa: BLE001
        pass
    return None


def _trim(evidence: dict, warnings: list[str]) -> tuple[dict, list[str]]:
    """按 §5.1 的顺序把 evidence 压到预算内；``elements_truncated`` 如实报数。"""
    def size() -> int:
        return len(json.dumps(evidence, ensure_ascii=False).encode("utf-8"))

    if size() <= EVIDENCE_BUDGET:
        return evidence, warnings

    total = int(evidence["elements_truncated"]["total"])
    # ① elements[]：按可定位性保留（已排序），从尾部砍
    elements = evidence["elements"]
    while elements and size() > EVIDENCE_BUDGET:
        elements.pop()
    if len(elements) < total:
        evidence["elements_truncated"] = {"total": total, "returned": len(elements)}
        warnings.append(f"evidence 截断：elements {total} → {len(elements)}")

    # ② logs：从尾部砍（保留最早的"尝试匹配"）
    logs = evidence["logs"]
    while logs and size() > EVIDENCE_BUDGET:
        logs.pop()
    if len(logs) < 5:
        warnings.append(f"evidence 截断：logs 5 → {len(logs)}")

    # ③ fingerprints：只留 status != "same" 的（_fingerprints 已经过滤过）
    return evidence, warnings


# ---------------------------------------------------------------------------
# §5.2 第二层校验：确定性复核（不阻断）
# ---------------------------------------------------------------------------


def verify(proposal: Proposal, archive_key: str) -> dict:
    """在归档 DOM 上求值，把命中数如实写进 ``verification``（§5.2）。

    ★ **不阻断**：机器不能替人决定"这条提案该不该看一眼"。
      ``verification.hits = 3`` 本身就是给审批人的关键信息 —— 他要看的
      正是"AI 以为唯一、实际有 3 个"这种分歧。

    用 ``TreeCache.resolve`` 四态（hit / multi / miss / unsupported）：
    ``unsupported`` 与 ``miss`` 刻意分开，"我们没能判断"不能被读成"元素消失了"。
    """
    empty = {"evaluated": False, "status": "unsupported", "hits": 0,
             "members_checked": 0}
    if proposal.kind == "none" or not archive_key:
        return empty
    try:
        cache = services_fingerprint.TreeCache()
        status, nodes = cache.resolve(archive_key, proposal.selector)
        checked = 0
        if proposal.kind == "multi":
            for m in proposal.members:
                _, m_nodes = cache.resolve(archive_key, m.selector)
                checked += 1 if m_nodes else 0
        return {
            "evaluated": True,
            "status": status,
            "hits": len(nodes),
            "members_checked": checked,
        }
    except Exception:  # noqa: BLE001
        return empty


# ---------------------------------------------------------------------------
# 内核
# ---------------------------------------------------------------------------


def _resolve_provider(model: str = "") -> tuple[provider_mod.Provider, dict]:
    """取启用的配置并造 provider。``ai_disabled`` 的两个来源都在这里判（§9.1）。"""
    if str(get_settings().ai_provider or "").strip().lower() == "none":
        raise _ai_disabled("AI 定位能力已被 TRACEVIEW_AI_PROVIDER=none 关闭")
    config = ai_registry.active_config()
    if config is None:
        raise _ai_disabled("DB 里没有启用的 AI provider 配置（ai_providers.enabled=1）")
    if model:
        config = {**config, "model": model}
    try:
        return provider_mod.create_provider(config), config
    except ValueError as exc:
        raise _ai_disabled(str(exc)) from exc


def analyze_step(
    trace_id: int,
    action_key: str,
    *,
    archive_key: str = "",
    model: str = "",
    provider: provider_mod.Provider | None = None,
) -> dict:
    """单 step 的 AI 定位分析（§4 内核），返回 ``{"proposal": item, "warnings": [...]}``。

    ``provider`` 可注入（测试用）；不给则从 DB 配置造。

    流程严格按 §4：evidence → chat → validate → verify → store。
    **回灌只做一次**（D5）：provider 最多被调用 2 次；第二次仍不合 schema
    直接 ``invalid_output``，不重试、不落盘。
    """
    # ① 配置检查要先做：ai_disabled 不该等到组装完 evidence 才报
    if provider is None:
        provider, config = _resolve_provider(model)
    else:
        config = {"model": model or "injected"}

    # ★ 实体校验必须在 find_archive **之前**（§9.1 的 404 优先级）：
    #   trace / action 不存在时若先查归档，会先撞上 no_archive(409)，
    #   把一个"路径写错了"说成"还没归档"。build_evidence 里也校验一次，
    #   是为了它被单独调用时同样正确。
    index_db.get_trace(trace_id)
    if index_db.get_action(trace_id, action_key) is None:
        raise NotFound(f"action {action_key} 不存在")

    manifest = find_archive(trace_id, action_key, archive_key)
    ak = str(manifest.get("archive_key") or "")
    evidence, warnings = build_evidence(trace_id, action_key, ak, manifest=manifest)

    # ② 视觉决策（§7）：默认 L0，只在证据不足时按需开图。
    #    ``vision_enabled`` 来自 DB 配置；注入配置不可用（provider 是测试注入的）
    #    时保守地按"模型吃图"处理，由 attach 自己按 0 帧降级。
    from traceview.api import services_ai_vision as vision  # 惰性，避免环

    vision_enabled = bool(config.get("vision", 1))
    evidence, v_warns, image = vision.attach(
        trace_id, evidence, vision_enabled=vision_enabled,
    )
    warnings.extend(v_warns)

    schema = proposal_schema()
    user = USER_PROMPT.format(
        trace_id=trace_id, action_key=action_key,
        evidence_json=json.dumps(evidence, ensure_ascii=False),
    )
    # §7.6：文字在前、图在后；没图时 inject 返回纯字符串（老路径不变）
    user_content = vision.inject(str(config.get("protocol") or ""), user, image)
    timeout = float(config.get("timeout_s") or 120)

    # ③ 第一轮
    result = provider.chat(system=SYSTEM_PROMPT, user=user_content,
                           schema=schema, timeout=timeout)
    if not result.ok and result.error_kind not in (None, "schema"):
        raise _upstream_error(result)
    proposal, err, raw = _validate(result)

    if proposal is None:
        # ④ 回灌（唯一一次，D5）。**不附图** —— §7.7「单次 analyze 最多
        #   1 张图」，回灌是为了修格式，不是重新看页面。
        retry_user = RETRY_PROMPT.format(pydantic_error=err, raw=raw)
        result2 = provider.chat(system=SYSTEM_PROMPT, user=retry_user,
                                schema=schema, timeout=timeout)
        if not result2.ok and result2.error_kind not in (None, "schema"):
            raise _upstream_error(result2)
        proposal, err2, raw2 = _validate(result2)
        if proposal is None:
            raise _invalid_output(
                f"两次输出都不合 schema：{err2}",
                provider_mod.redact(raw2, []),
            )

    # ⑤ 确定性复核（不阻断）
    verification = verify(proposal, ak)
    if verification["status"] != "hit" and proposal.kind == "single":
        warnings.append(
            f"确定性复核：selector 命中 {verification['hits']} 个"
            f"（{verification['status']}），请审批时留意"
        )

    # ⑥ 落盘
    page_key = _page_key_for(manifest)
    data = services_proposals.create_proposal(
        page_key,
        trace_id=trace_id,
        action_key=action_key,
        archive_key=ak,
        proposal=proposal.model_dump(),
        verification=verification,
        model=str(config.get("model") or ""),
    )
    # ★ 按 create_proposal 明确给出的新 id 取，**不要**在 items 里按
    #   action_key/archive_key 反查第一条：同一 step 允许重复分析并留多条
    #   提案，反查永远取到最旧那条，界面会显示上一次的结论（看起来"没反应"）。
    item = next(
        i for i in data["items"] if i.get("id") == data.get("proposal_id")
    )
    return {"proposal": item, "warnings": warnings}


def _validate(result: provider_mod.ChatResult) -> tuple[Proposal | None, str, str]:
    """把 provider 结果过 pydantic。返回 ``(proposal, error, raw)``。

    ``error_kind='schema'`` 是 provider 自己解析 JSON 失败，也当作一次
    校验失败交给回灌处理（不重试、不特殊化）。
    """
    raw = result.raw or ""
    if result.content is None:
        return None, result.error or "模型没有产出 JSON 对象", raw
    try:
        return Proposal.model_validate(result.content), "", raw
    except ValidationError as exc:
        # 给模型看的是**人可读的校验错误**（回灌 prompt 会原样嵌进去），
        # 不是 Python repr —— 后者满是引号和类型对象，模型读不动。
        return None, str(exc), raw
    except (TypeError, ValueError) as exc:
        return None, str(exc), raw


def _page_key_for(manifest: dict) -> str:
    """归档属于哪个页面（与 ``services_pages.archive_page_key`` 同一口径）。

    ★ 不让 AI 猜 page_key：它由 manifest 里的 host/path_pattern 派生，
      是服务端能独立验证的事实。
    """
    from traceview.api import services_pages

    return services_pages.page_key_for(
        str(manifest.get("host") or ""),
        str(manifest.get("path_pattern") or "/"),
    )


__all__ = [
    "Member",
    "Proposal",
    "proposal_schema",
    "SYSTEM_PROMPT",
    "USER_PROMPT",
    "RETRY_PROMPT",
    "AIError",
    "EVIDENCE_BUDGET",
    "build_evidence",
    "find_archive",
    "verify",
    "analyze_step",
]
