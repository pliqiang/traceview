import pathlib
p = pathlib.Path("screens/Traces.tsx")
s = p.read_text(encoding="utf-8")

# 按比例分满 1344（扣除左右 padding 24 与 5 个 12px 列距 = 60）
# 可用 1260。分配：名称 30% / 状态 10% / 内容 26% / 大小 12% / 时间 13% / 操作 9%
s = s.replace(
 'const COLS = { name: 200, status: 96, content: 236, size: 104, time: 132, act: 88 };',
 '''/* 6 列按比例填满整行（flex 代理，份额之和 = 1）。
 * 比例依据各列内容的相对宽度：
 *   名称最宽（sha 或测试名） · 状态只需装徽章 · 内容三段计数 · 大小含体量条 · 时间固定 · 操作 2 图标
 *
 * 用 `flexGrow` 而不是固定像素：窗口宽度变化时整表一起伸缩，
 * 不会出现「右边空一大块」或「挤到换行」。 */
const COLS = { name: 30, status: 10, content: 26, size: 12, time: 13, act: 9 } as const;
const grow = (n: number) => ({ flex: `${n} 1 0%` });''')

# 所有 style={{ width: COLS.x }} 换成 grow
for k in ["name", "status", "content", "size", "time", "act"]:
    s = s.replace(f'style={{{{ width: COLS.{k} }}}}', f'style={{grow(COLS.{k})}}')

p.write_text(s, encoding="utf-8")
print("grow 用量:", s.count("grow(COLS."))
