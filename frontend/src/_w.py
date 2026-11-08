import pathlib
p = pathlib.Path("screens/Traces.tsx")
s = p.read_text(encoding="utf-8")

# 名称列定宽
s = s.replace(
 '      {/* 名称 */}\n      <div className="flex min-w-0 flex-col gap-0.5">',
 '      {/* 名称 —— 定宽，不参与弹性分配 */}\n      <div style={{ width: COLS.name }} className="flex min-w-0 shrink-0 flex-col gap-0.5">')

# 状态列定宽
s = s.replace(
 '      {/* 状态 */}\n      <div>\n        {failed ? (',
 '      {/* 状态 —— 紧跟名称，中间不留空白 */}\n      <div style={{ width: COLS.status }} className="shrink-0">\n        {failed ? (')

# 内容列定宽 + 后面加 spacer
s = s.replace(
 '      {/* 内容：三段计数合并，数字等宽右对齐形成可纵扫的列 */}\n      <div className="mono flex items-baseline gap-1.5 text-[12.5px] whitespace-nowrap text-muted-foreground">',
 '      {/* 内容：三段计数合并，数字等宽右对齐形成可纵扫的列 */}\n      <div\n        style={{ width: COLS.content }}\n        className="mono flex shrink-0 items-baseline gap-1.5 text-[12.5px] whitespace-nowrap text-muted-foreground"\n      >')

# 在内容 div 之后插入 spacer（内容 div 的结束标签后）
marker = '''        <span className="text-2xs text-faint-foreground">帧</span>
      </div>
'''
assert marker in s
s = s.replace(marker, marker + '''
      {/* ★ 中间空白：两组信息分别贴住左右，中间空着就是空着 */}
      <span className="min-w-0 flex-1" />
''', 1)

# 大小列定宽
s = s.replace(
 '      {/* 大小 + 体量条：log 压缩让 19.7MB 的异常样本一眼可见 */}\n      <div className="flex items-center gap-2.5">',
 '      {/* 大小 + 体量条：log 压缩让 19.7MB 的异常样本一眼可见 */}\n      <div style={{ width: COLS.size }} className="flex shrink-0 items-center gap-2.5">')

# 时间列定宽
s = s.replace(
 '      {/* 时间 */}\n      <div className="mono text-[12px] whitespace-nowrap text-muted-foreground">',
 '      {/* 时间 */}\n      <div\n        style={{ width: COLS.time }}\n        className="mono shrink-0 text-[12px] whitespace-nowrap text-muted-foreground"\n      >')

# 操作列定宽
s = s.replace(
 '      {/* 操作：槽位常驻（w-8 × 2），加按钮不改结构 */}\n      <div className="flex items-center justify-end gap-0.5">',
 '      {/* 操作：槽位常驻（w-7 × 2），加按钮不改结构 */}\n      <div style={{ width: COLS.act }} className="flex shrink-0 items-center justify-end gap-0.5">')

p.write_text(s, encoding="utf-8")
print("COLS. 使用次数:", s.count("COLS."))
