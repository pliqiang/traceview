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

from pydantic import BaseModel, Field, field_validator, model_validator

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
    def _shape_must_match_kind(self) -> "Proposal":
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
