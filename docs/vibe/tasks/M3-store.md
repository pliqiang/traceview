# M3 存储层

> **依赖**：无（只碰文件系统）
> **被依赖**：M5（读写分区）
> **预估**：7 个执行任务 + 1 个复核门禁

---

## 目标

实现 `pages/{page_key}/ai_suggestions.json` 的读写，按 `archive_key` 分区，
原子写 + `page_lock` 保护，`revision` 自增。

**关键约束**：这一层**绝不能碰 `locators.json`**。

---

## 文件结构（契约）

```json
{
  "page_key": "p56cbaf7efe9fccd",
  "suggestions_version": "ai-suggestions/1",
  "revision": 3,
  "saved_at": "2026-11-14T12:00:00Z",
  "by_archive": {
    "4c9bc87e153fee76": {
      "analyzed_at": "...",
      "model": "claude-...",
      "region_id": "r-mw80pora",
      "turns": 2,
      "stop_reason": "all_hit",
      "usage": {"input_tokens": 18240, "output_tokens": 3210},
      "trace": [{"turn": 0, "proposed": 30, "passed": 27}],
      "items": [
        {
          "key": "e1",
          "identity_sel": "div:nth-of-type(2) > ...",
          "selector": "div[title=\"V11\"]",
          "kind": "css",
          "confidence": 80,
          "ai_why": "...",
          "verified": {"evaluated": true, "status": "hit", "hits": 1, "same_target": true},
          "level": "region",
          "turns_used": 1,
          "created_at": "..."
        }
      ]
    }
  }
}
```

---

## 任务清单

### T3-1 加 `layout.page_suggestions()`

- [ ] 在 `traceview/store/layout.py` 加函数，紧挨 `page_locators`
- [ ] docstring 说清「与 `page_proposals`/`page_locators` 的分工」
- [ ] 返回 `page_dir(page_key) / "ai_suggestions.json"`
- [ ] 测试：路径正确

**验收**：`page_suggestions("p1")` 返回期望 Path

---

### T3-2 创建 store 模块与 `empty_suggestions()`

- [ ] 新建 `traceview/api/services_ai_suggest_store.py`
- [ ] `SUGGESTIONS_VERSION = "ai-suggestions/1"`
- [ ] `empty_suggestions(page_key) -> dict`：返回空骨架（`revision: 0`、`by_archive: {}`）
- [ ] 测试：骨架字段完整

**验收**：测试全绿

---

### T3-3 实现 `read_suggestions()`

- [ ] 文件不存在 → 返回空骨架（**不是 404**）
- [ ] 文件损坏（非法 JSON / 非 dict）→ 抛 `HTTPException(404)`，detail 说清是哪一页
- [ ] **必须捕获 `UnicodeDecodeError`**（它是 `ValueError` 子类但也要显式列出，
  参照 `services_proposals.py` 的教训）
- [ ] `setdefault` 补齐缺失字段（`revision` / `by_archive` / `saved_at`）
- [ ] 测试：不存在 / 损坏 / 正常 三种

**验收**：测试全绿

---

### T3-4 实现原子写 `_write()`

- [ ] tmp 文件 + `os.replace`（与 `services_proposals._write` 同构）
- [ ] `revision` 从**当前文件**读出后 +1，不从调用方传入
- [ ] 损坏文件**不静默覆盖**：先走 `read_suggestions` 校验，损坏就抛 404
- [ ] `saved_at` 用 UTC ISO
- [ ] 测试：两次写入 revision 递增为 1→2→3

**验收**：测试全绿

---

### T3-5 实现 `write_partition()` / `read_partition()`

- [ ] `write_partition(page_key, archive_key, part)`：
  - 持 `page_lock(page_key)`
  - read-modify-write：只替换该 `archive_key` 的分区，其他分区不动
  - 返回完整文档
- [ ] `read_partition(page_key, archive_key) -> dict | None`
- [ ] 测试：
  - 写 A 归档不影响 B 归档
  - 同一归档二次写入是**覆盖**不是追加

**验收**：两条测试通过

---

### T3-6 实现 `merged_partition()` / `drop_item()` / `clear_partition()`

- [ ] `merged_partition(page_key, archive_key)`：跨该归档的**所有**分区聚合 items
  （因为实际存储可能按 `region_id` 细分）
- [ ] `drop_item(page_key, archive_key, key) -> bool`：删单条，返回是否删到
- [ ] `clear_partition(page_key, archive_key) -> bool`：清空该归档分区
- [ ] 三者都持 `page_lock`
- [ ] 测试：各一条 + 不存在时返回 False

**验收**：测试全绿

---

### T3-7 并发与隔离测试

- [ ] `tests/test_ai_suggest_store.py` 加并发测试：
  - 两个线程同时 `write_partition` 不同归档 → 两条都在，revision=2
  - 两个线程同时写**同一**归档 → 不丢 key（最后一个赢，但结构完整）
- [ ] 测试：写了一大堆后 `read_suggestions` 能完整读回（round-trip）

**验收**：并发测试稳定通过（跑 3 次不 flaky）

---

### T3-8 确认不碰 locators

- [ ] 测试：调用所有 store 函数后，`layout.page_locators(page_key)` **不存在**
- [ ] 这个测试是**结构性的**，防止将来有人在这里"顺手"写定位

**验收**：测试通过，且断言信息说清为什么

---

### T3-9 质量门禁

- [ ] `mypy traceview/api/services_ai_suggest_store.py --ignore-missing-imports` → 0 error
- [ ] `ruff check` → 0 error
- [ ] `pytest tests/test_ai_suggest_store.py -q` → 全绿
- [ ] `pytest -q` → 560+ passed

**验收**：四条全过

---

## 🔍 复核门禁（subagent）

```
你是独立复核者。复核 rebuild/traceview/api/services_ai_suggest_store.py
与 rebuild/traceview/store/layout.py 的新增部分。

必读：
- rebuild/docs/vibe/high-level-design.md（§4.3 接口定义）
- rebuild/docs/ai-locator-v3-plan.md（§5.4 落盘结构）

必须实际验证：
1. 原子写真的原子吗？杀掉进程模拟（或在写 tmp 后抛异常），
   确认目标文件要么是旧内容要么是新内容，不会半截。
2. revision 自增：连续写 3 次，报告 revision 值。
3. 按 archive 隔离：写 archA 和 archB，确认互不影响。
   把读出的 JSON 贴出来。
4. 损坏文件：手工写一个非法 JSON，确认抛 404 而不是静默覆盖或 500。
5. 并发：用 threading 起两个线程同时写，跑 3 次看是否 flaky。
6. 【关键】确认它**没有**写到 locators.json。
   检查代码里有没有出现 page_locators。
7. mypy / ruff 自己跑。

返回 PASS / NEEDS_FIX / BLOCKED。
不要改代码。
```

**门禁规则**：PASS → 进 M4；NEEDS_FIX → 修复重审（最多 2 轮）。
