"""AI 定位辅助生成的**共享契约** —— 与「在哪一层分析」无关的部分。

为什么单独一个模块
==================

四个层级（trace 包 / DOM 页面 / 切块 / 单元素）的分析流程各自不同，
但它们产出的是同一种东西：**一次写入提案**。所以下面这些必须共用一份：

- 提案的字段与约束（``Proposal`` / ``Member``）
- 发送给模型的 JSON Schema（``proposal_schema``）
- 统一的错误类型与错误码（``AIError``）
- 长度上限常量（避免"schema 合法但 merge 必失败"）

这个模块**不依赖任何层级的知识** —— 没有 trace_id、没有 action_key、
没有 page_key、没有 region_id。它只描述"一条定位建议长什么样"。

层级相关的实现在各自的模块里：

- ``services_ai_scope``：四个层级的 evidence 组装与入口
- ``services_ai``：调模型、校验、复核、落提案的通用流程
- ``services_ai_vision``：图片注入（图片来源通过 ``frame_source`` 注入）
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

# ---------------------------------------------------------------------------
# 长度上限（与 services_locators 的清洗规则对齐）
# ---------------------------------------------------------------------------

#: selector / container 上限。取 500 而不是更宽的值，是为了避免
#: "schema 合法但 ``services_locators._clean_item`` 必拒"的提案 ——
#: 那种提案在最后一步 merge 时失败，人已经点过批准了才报错。
MAX_SELECTOR = 500

#: 一条 ``multi`` 提案里 members 的条数上限（等于 ``MAX_PER_COLLECT``）。
MAX_MEMBERS = 128

#: ``why`` 的上限。够说清理由，又不至于让模型写小作文。
MAX_WHY = 400

#: 单个 member 的 ``text`` 上限。
MAX_TEXT = 200


# ---------------------------------------------------------------------------
# 错误
# ---------------------------------------------------------------------------


class AIError(Exception):
    """带机器码与 HTTP 状态的业务错误。

    ``error`` 是对外的机器码（前端按它分支），``detail`` 是给人看的原因。
    两者都要有：只有机器码则人不知道该改什么，只有文本则前端没法判断。
    """

    def __init__(self, error: str, detail: str, *, status: int = 400) -> None:
        super().__init__(detail)
        self.error = error
        self.detail = detail
        self.status = status


def no_archive() -> AIError:
    """归档不存在 —— 没有可用来复核的 DOM，分析无从谈起。"""
    return AIError("no_archive", "该 trace 还没有归档，无法复核定位", status=409)


def ai_disabled(reason: str) -> AIError:
    """AI 能力未启用。"""
    return AIError("ai_disabled", reason, status=503)


def invalid_output(detail: str, raw: str = "") -> AIError:
    """模型两次都没给出合规输出。带上原始输出摘要，便于定位是哪类问题。"""
    msg = detail if not raw else f"{detail}｜raw={raw[:500]}"
    return AIError("invalid_output", msg, status=422)


def upstream_error(kind: str, detail: str) -> AIError:
    """上游模型服务故障（认证 / 限流 / 网络 / 服务端）。"""
    return AIError("upstream_error", f"{kind}｜{detail}", status=502)


def config_error(detail: str) -> AIError:
    """配置错误（base_url / model / key 写错）—— 不是上游故障，别让人去重试。"""
    return AIError("ai_config_error", detail, status=422)


# ---------------------------------------------------------------------------
# 提案契约
# ---------------------------------------------------------------------------


class Member(BaseModel):
    """``multi`` 提案里的一个成员。"""

    selector: str = Field(min_length=1, max_length=MAX_SELECTOR)
    text: str = Field(default="", max_length=MAX_TEXT)

    @field_validator("text", mode="before")
    @classmethod
    def _no_null_text(cls, v: Any) -> Any:
        return "" if v is None else v


class Proposal(BaseModel):
    """AI 的一条定位提案。

    ``kind`` 说明这条提案要生成什么形状的定位：

    - ``single``：一个元素
    - ``multi``：一组同类元素（必须给 ``members`` + ``container``）
    - ``region``：一块区域（容器本身，写 ``regions/2``）
    - ``none``：看出来了不该生成定位（例如目标不存在）

    ★ 这个契约**不含"我修的是哪条已有定位"**。修复已有定位是另一个功能
      （需要 ``locator_id`` + 替换语义），不在这里混进来。
    """

    kind: Literal["single", "multi", "region", "none"]
    # ★ 用 ``str`` + 空串而不是 ``str | None``：pydantic v2 对 ``str | None``
    #   生成 ``anyOf: [{type:string}, {type:null}]``，而 provider 的
    #   strict 转换器只认扁平的 ``type`` 字段（OpenAI strict 要求
    #   可空字段写成 ``type: [string, null]``）。用空串既保持 schema 扁平，
    #   又不影响"没给 selector"的语义（空串在 kind 校验里等于没给）。
    selector: str = Field(default="", max_length=MAX_SELECTOR)
    members: list[Member] = Field(default_factory=list, max_length=MAX_MEMBERS)
    container: str = Field(default="", max_length=MAX_SELECTOR)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    why: str = Field(default="", max_length=MAX_WHY)
    unknown: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _shape_must_match_kind(self) -> Proposal:
        if self.kind in ("single", "none") and self.members:
            raise ValueError("kind=single/none 时 members 必须为空")
        if self.kind != "none" and not self.selector:
            raise ValueError(f"kind={self.kind} 必须给 selector")
        if self.kind == "multi":
            if not self.members:
                raise ValueError("kind=multi 必须给 members（不能只给 >> nth=N）")
            if not self.container:
                raise ValueError("kind=multi 必须给 container（共同父容器）")
        if self.kind == "region" and not self.container:
            raise ValueError("kind=region 必须给 container")
        return self

    @field_validator("selector", "container", mode="before")
    @classmethod
    def _empty_string_is_null(cls, v: Any) -> Any:
        return None if v == "" else v


def proposal_schema() -> dict:
    """给模型看的 JSON Schema（``Proposal`` 的 dumps，附 strict 兼容开关）。

    ★ 这里是**通用形态**：不带 ``additionalProperties: false``、不强制
      全字段 required。OpenAI 的 strict 模式要求那两个条件，由
      ``services_ai_provider.to_strict_schema()`` 在发送前转换。
      分开的理由：Claude 走 forced ``tool_choice``，用的是通用形态。
    """
    return Proposal.model_json_schema()


# ---------------------------------------------------------------------------
# 层级① 切块：AI 定位候选契约（M5 / T5-1）
# ---------------------------------------------------------------------------
#
# 为什么与 ``Proposal`` 分开而不是扩它
# ===================================
#
# ``Proposal`` 回答的是「生成什么形状的定位」（single / multi / region / none），
# 一次调用回**一条**。切块批量生成的形状完全不同：一次调用回**一批**
# ``{key → selector}``，key 是前端生成的、必须原样回填。
#
# 混进 ``Proposal`` 会带来两种死法：给 ``Proposal`` 加 ``results`` 字段后
# 老的 ``proposal_schema()`` 跟着变宽（strict 转换、既有调用方的模型行为都会
# 漂移）；或者给 ``Proposal`` 加 ``key`` 后单元素层级被迫编一个假 key。
# 所以新增两个模型，``Proposal`` / ``proposal_schema()`` 一个字节都不动。
#
# ★ ``extra="forbid"`` 不是可选项：模型多返一个字段说明它没读 schema，
#   这种输出不应进业务层（v3 §6.0.4）。而 ``min_length=1`` 挡的是最危险的
#   静默失败 —— 模型**什么都没返回**时 ``{"results": []}`` 会解析成功，
#   于是「0 条产出」被当成「成功」（v3 §6.0.1 实测过）。

#: ``key`` 的上限。前端用 ``${regionId}:${index}``，64 足够且能挡住把整段
#: 文本塞进 key 的畸形输入（key 会进 dedupe 字典与响应体）。
MAX_KEY = 64

#: 一次工具调用/一批里最多几条候选。与 v3 §9「单批 30」不是同一个数：
#: 这是**契约上限**（模型一次最多回 64 条），分批由编排层负责。
MAX_BATCH_ITEMS = 64


class SuggestItem(BaseModel):
    """模型给出的**一条**定位候选（T5-1）。

    ``kind`` 由模型声明，但**服务端仍会独立判定**（``classify_selector``）——
    声明的价值是让模型自己先想清楚要写 CSS 还是 XPath，判定的权威方是服务端
    （v3 §6.0.5：「不信声明」）。这里用 ``Literal`` 而不是放宽成 ``str``：
    ``kind="js"`` 这种输出必须在结构层就被挡掉，而不是流到业务层再猜。
    """

    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=MAX_KEY)
    selector: str = Field(min_length=1, max_length=MAX_SELECTOR)
    kind: Literal["css", "xpath"]
    why: str = Field(default="", max_length=MAX_WHY)


class SuggestResult(BaseModel):
    """模型的一次完整产出（T5-1）。

    ``give_up_keys`` 让模型能**主动退出**（v3 §6A.3.4）：在无解元素上死循环
    比诚实说"找不到"更贵，而一条错误的定位比"没给出"更有害。
    """

    model_config = ConfigDict(extra="forbid")

    # ★ min_length=1：挡住 {"results": []} 静默成功（见上面的模块注释）
    results: list[SuggestItem] = Field(min_length=1, max_length=MAX_BATCH_ITEMS)
    give_up_keys: list[str] = Field(default_factory=list, max_length=MAX_BATCH_ITEMS)


def validate_batch(content: Any) -> tuple[list[SuggestItem], list[dict]]:
    """逐条校验，返回 ``(合法条目, 被拒条目)``。**单条坏不毁整批**（T5-2）。

    为什么必须逐条而不是整批 ``model_validate``
    ==========================================

    30 条里 3 条形状坏时，整批校验会让 27 条好的一起被丢掉，而且重试时
    模型拿不到"哪 3 条坏了"的信号（它只看到一句"格式错"）。逐条则保住 27 条、
    把 3 条连同 ``index`` 与具体原因送进重试队列 —— 那正是模型能改的最小信息。

    ★ ``results`` 不是 list 时返回空列表 + 一条 ``{"reason": "shape"}``：
      这时**没有**任何可取条目，但也不抛异常。抛异常会让「模型回了畸形
      JSON」升级成 500，而它本该是一条可重试的业务失败（v3 §6.0.7）。

    ★ ``index`` 是**原始数组下标**，不是"第几个坏条"。模型只看到自己的输出，
      按下标定位才能对上它写的那一条。
    """
    if not isinstance(content, dict):
        return [], [{"reason": "shape", "detail": "模型输出不是 JSON 对象"}]

    raw_items = content.get("results")
    if not isinstance(raw_items, list):
        return [], [{"reason": "shape", "detail": "results 不是数组"}]

    ok: list[SuggestItem] = []
    bad: list[dict] = []
    for index, item in enumerate(raw_items):
        try:
            ok.append(SuggestItem.model_validate(item))
        except ValidationError as exc:
            errors: list[Any] = list(exc.errors())
            first: Any = errors[0] if errors else {}
            bad.append(
                {
                    "reason": "shape",
                    "index": index,
                    # ``loc`` 说明是哪个字段坏的；只看 msg 时 "Input should be
                    # 'css' or 'xpath'" 不知道说的是 kind 还是别的字段。
                    "detail": f"{_loc(first)}: {first.get('msg') or ''}".strip(": "),
                }
            )
    return ok, bad


def _loc(error: Any) -> str:
    """pydantic 错误的字段路径（``('kind',)`` → ``"kind"``，空则 ``"item"``）。

    ★ 参数放宽成 ``Any`` 而不是 ``dict``：pydantic 的 ``errors()`` 返回
      ``list[ErrorDetails]``（TypedDict），直接注成 ``dict`` 会被 mypy 判
      ``typeddict-item`` / ``arg-type`` 两个错。这里只用 ``.get()``，
      运行时对任何 Mapping 都成立。
    """
    if not isinstance(error, dict):
        return "item"
    loc = error.get("loc") or ()
    parts = [str(p) for p in loc if str(p) != "__root__"]
    return ".".join(parts) or "item"


def give_up_keys_of(content: Any) -> list[str]:
    """从模型产出里取 ``give_up_keys``，**只保留合法字符串**。

    ★ 单独一个函数而不是让调用方 ``content.get(...)``：这个字段直接决定
      "哪些元素不再进下一轮"，模型回 ``{"give_up_keys": "e1"}``（字符串而不是
      数组）时必须返回空列表而不是把字符串当可迭代对象逐字符拆成
      ``{"e", "1"}`` —— 那会让 e1 之外的 key 也被顺手放弃。
    """
    if not isinstance(content, dict):
        return []
    raw = content.get("give_up_keys")
    if not isinstance(raw, list):
        return []
    return [k for k in raw if isinstance(k, str) and k]


def result_schema() -> dict:
    """给模型看的 ``SuggestResult`` JSON Schema（中性形态，见 ``proposal_schema``）。"""
    return SuggestResult.model_json_schema()



# ---------------------------------------------------------------------------
# 把 provider 的失败结果翻译成对外错误
# ---------------------------------------------------------------------------

#: 这些 ``error_kind`` 是"我们配错了"，不是"上游挂了"。
#:
#: ★ 分开的理由：两类对用户的要求相反 —— 配错要人去改设置（重试没用），
#: 上游挂了可以稍后重试。混在一起会让人对着 502 反复点重试。
_CONFIG_KINDS = frozenset({"bad_request"})


def for_chat_result(result: Any) -> AIError:
    """``ChatResult`` 失败 → 对应的 ``AIError``。

    ``auth`` / ``rate`` / ``upstream`` / ``network`` 都归入 ``upstream_error``
    （502，可重试）；``bad_request`` 归入 ``ai_config_error``（422，去改配置）。
    """
    kind = str(getattr(result, "error_kind", "") or "upstream")
    detail = str(getattr(result, "error", "") or "")
    if kind in _CONFIG_KINDS:
        return config_error(detail)
    return upstream_error(kind, detail)


__all__ = [
    "MAX_BATCH_ITEMS",
    "MAX_KEY",
    "MAX_MEMBERS",
    "MAX_SELECTOR",
    "MAX_TEXT",
    "MAX_WHY",
    "AIError",
    "Member",
    "Proposal",
    "SuggestItem",
    "SuggestResult",
    "ai_disabled",
    "config_error",
    "for_chat_result",
    "give_up_keys_of",
    "invalid_output",
    "no_archive",
    "proposal_schema",
    "result_schema",
    "upstream_error",
    "validate_batch",
]
