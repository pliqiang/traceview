import pathlib
p = pathlib.Path("screens/Traces.tsx")
s = p.read_text(encoding="utf-8")

# ── 表头：字号 12px，行高 44 ──
s = s.replace(
 'className="flex items-center gap-x-3 border-b border-border-strong bg-background/40 py-2 pr-7 pl-3 text-2xs font-medium tracking-[0.075em] text-faint-foreground uppercase"',
 'className="flex items-center gap-x-3 border-b border-border-strong bg-background/40 py-2.5 pr-6 pl-4 text-xs font-medium tracking-[0.06em] text-faint-foreground"')

# 表头：在「内容」之后插入 spacer（两组之间）
s = s.replace('''        <span role="columnheader" style={{ width: COLS.content }} className="shrink-0">
          内容
        </span>
        <span role="columnheader" style={{ width: COLS.size }} className="shrink-0">''',
'''        <span role="columnheader" style={{ width: COLS.content }} className="shrink-0">
          内容
        </span>
        {/* 两组信息之间的呼吸：两侧都有内容夹住，所以不像"没填满" */}
        <span className="min-w-0 flex-1" />
        <span role="columnheader" style={{ width: COLS.size }} className="shrink-0">''')

# ── 数据行：py-4 抬行高到 56，pl-4 pr-6 ──
s = s.replace(
 'className="group relative flex cursor-pointer items-center gap-x-3 border-b border-border/60 py-2.5 pr-7 pl-3 transition-colors last:border-b-0 hover:bg-accent focus-visible:bg-accent focus-visible:outline-none"',
 'className="group relative flex cursor-pointer items-center gap-x-3 border-b border-border/60 py-4 pr-6 pl-4 transition-colors last:border-b-0 hover:bg-accent focus-visible:bg-accent focus-visible:outline-none"')

# 数据行：内容列之后插 spacer
s = s.replace('''        <span className="text-2xs text-faint-foreground">帧</span>
      </div>
''',
'''        <span className="text-xs text-faint-foreground">帧</span>
      </div>

      {/* 两组信息之间的呼吸 */}
      <span className="min-w-0 flex-1" />
''', 1)

# ── 字号放大 ──
# 名称
s = s.replace('mono text-[13.5px] font-medium tracking-[0.012em] text-primary',
              'mono text-[15px] font-semibold tracking-[0.01em] text-primary')
# .zip 后缀
s = s.replace('mono text-[11.5px] text-faint-foreground">.zip',
              'mono text-[13px] text-faint-foreground">.zip')
# 名称副行
s = s.replace('<div className="mono truncate text-2xs text-faint-foreground">\n            <span className="mr-1 font-sans">trace_key</span>',
              '<div className="mono truncate text-xs text-faint-foreground">\n            <span className="mr-1 font-sans">trace_key</span>')
# 失败错误行
s = s.replace('truncate text-2xs text-danger', 'truncate text-xs text-danger')

# 状态徽章：h-7 / text-13
s = s.replace('mono inline-flex h-6 items-center gap-1.5 rounded-full border border-danger/25 bg-danger/10 px-2.5 text-[11.5px] whitespace-nowrap text-danger',
              'mono inline-flex h-7 items-center gap-2 rounded-full border border-danger/30 bg-danger/10 px-3 text-[13px] whitespace-nowrap text-danger')
s = s.replace('mono inline-flex h-6 items-center gap-1.5 rounded-full border border-success/25 bg-success/10 px-2.5 text-[11.5px] whitespace-nowrap text-success',
              'mono inline-flex h-7 items-center gap-2 rounded-full border border-success/30 bg-success/10 px-3 text-[13px] whitespace-nowrap text-success')

# 内容列：14px
s = s.replace('mono flex shrink-0 items-baseline gap-1.5 text-[12.5px] whitespace-nowrap text-muted-foreground',
              'mono flex shrink-0 items-baseline gap-2 text-[14px] whitespace-nowrap text-muted-foreground')
# 内容里的「操作/快照/帧」标签
s = s.replace('<span className="text-2xs text-faint-foreground">操作</span>',
              '<span className="text-xs text-faint-foreground">操作</span>')
s = s.replace('<span className="text-2xs text-faint-foreground">快照</span>',
              '<span className="text-xs text-faint-foreground">快照</span>')

# 数字容器跟着放大到 w-9（4 位数够用）
s = s.replace('inline-block w-8 text-right tabular-nums', 'inline-block w-9 text-right tabular-nums')

# 大小：14px
s = s.replace('mono w-[9ch] text-[12px] whitespace-nowrap text-foreground',
              'mono w-[10ch] text-[14px] whitespace-nowrap text-foreground')

# 时间：13.5px
s = s.replace('className="mono shrink-0 text-[12px] whitespace-nowrap text-muted-foreground"',
              'className="mono shrink-0 text-[13.5px] whitespace-nowrap text-muted-foreground"')

# 操作图标：h-8 w-8
s = s.replace('className="grid h-7 w-7 place-items-center rounded text-faint-foreground opacity-0 transition-opacity group-hover:opacity-100 hover:bg-accent hover:text-primary focus-visible:opacity-100"',
              'className="grid h-8 w-8 place-items-center rounded text-muted-foreground opacity-0 transition-opacity group-hover:opacity-100 hover:bg-accent hover:text-primary focus-visible:opacity-100"')
s = s.replace('className="grid h-7 w-7 place-items-center rounded text-faint-foreground opacity-0 transition-opacity group-hover:opacity-100 hover:bg-danger/15 hover:text-danger focus-visible:opacity-100"',
              'className="grid h-8 w-8 place-items-center rounded text-muted-foreground opacity-0 transition-opacity group-hover:opacity-100 hover:bg-danger/15 hover:text-danger focus-visible:opacity-100"')
s = s.replace('<ExternalLink className="h-3.5 w-3.5" />', '<ExternalLink className="h-4 w-4" />')
s = s.replace('<Trash2 className="h-3.5 w-3.5" />', '<Trash2 className="h-4 w-4" />')

# 合计行
s = s.replace('flex items-center gap-4 border-t border-border px-3 py-2 text-2xs text-faint-foreground',
              'flex items-center gap-5 border-t border-border px-4 py-2.5 text-xs text-faint-foreground')

p.write_text(s, encoding="utf-8")
print("done")
