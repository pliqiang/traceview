import pathlib
p = pathlib.Path("screens/Traces.tsx")
s = p.read_text(encoding="utf-8")

# 还原到上一版尺寸（放大的那版之前）
s = s.replace(
 'const COLS = {\n  name: 300,\n  status: 128,\n  content: 300,\n  size: 170,\n  time: 168,\n  act: 104,\n} as const;',
 'const COLS = { name: 200, status: 96, content: 236, size: 104, time: 132, act: 88 };')

# 表头
s = s.replace(
 'className="flex items-center gap-x-3 border-b border-border-strong bg-background/40 py-2.5 pr-6 pl-4 text-xs font-medium tracking-[0.06em] text-faint-foreground"',
 'className="flex items-center gap-x-3 border-b border-border-strong bg-background/40 py-2 pr-7 pl-3 text-2xs font-medium tracking-[0.075em] text-faint-foreground uppercase"')

# 删掉表头 spacer
s = s.replace('''        {/* 两组信息之间的呼吸：两侧都有内容夹住，所以不像"没填满" */}
        <span className="min-w-0 flex-1" />
''', "")

# 数据行
s = s.replace(
 'className="group relative flex cursor-pointer items-center gap-x-3 border-b border-border/60 py-4 pr-6 pl-4 transition-colors last:border-b-0 hover:bg-accent focus-visible:bg-accent focus-visible:outline-none"',
 'className="group relative flex cursor-pointer items-center gap-x-3 border-b border-border/60 py-2.5 pr-7 pl-3 transition-colors last:border-b-0 hover:bg-accent focus-visible:bg-accent focus-visible:outline-none"')

# 删掉数据行 spacer
s = s.replace('''
      {/* 两组信息之间的呼吸 */}
      <span className="min-w-0 flex-1" />
''', "")

# 字号还原
s = s.replace('mono text-[15px] font-semibold tracking-[0.01em] text-primary',
              'mono text-[13.5px] font-medium tracking-[0.012em] text-primary')
s = s.replace('mono text-[13px] text-faint-foreground">.zip',
              'mono text-[11.5px] text-faint-foreground">.zip')
s = s.replace('<div className="mono truncate text-xs text-faint-foreground">\n            <span className="mr-1 font-sans">trace_key</span>',
              '<div className="mono truncate text-2xs text-faint-foreground">\n            <span className="mr-1 font-sans">trace_key</span>')
s = s.replace('truncate text-xs text-danger', 'truncate text-2xs text-danger')

# 徽章
s = s.replace('mono inline-flex h-7 items-center gap-2 rounded-full border border-danger/30 bg-danger/10 px-3 text-[13px] whitespace-nowrap text-danger',
              'mono inline-flex h-6 items-center gap-1.5 rounded-full border border-danger/25 bg-danger/10 px-2.5 text-[11.5px] whitespace-nowrap text-danger')
s = s.replace('mono inline-flex h-7 items-center gap-2 rounded-full border border-success/30 bg-success/10 px-3 text-[13px] whitespace-nowrap text-success',
              'mono inline-flex h-6 items-center gap-1.5 rounded-full border border-success/25 bg-success/10 px-2.5 text-[11.5px] whitespace-nowrap text-success')

# 内容列
s = s.replace('mono flex shrink-0 items-baseline gap-2 text-[14px] whitespace-nowrap text-muted-foreground',
              'mono flex shrink-0 items-baseline gap-1.5 text-[12.5px] whitespace-nowrap text-muted-foreground')
s = s.replace('<span className="text-xs text-faint-foreground">操作</span>',
              '<span className="text-2xs text-faint-foreground">操作</span>')
s = s.replace('<span className="text-xs text-faint-foreground">快照</span>',
              '<span className="text-2xs text-faint-foreground">快照</span>')
s = s.replace('<span className="text-xs text-faint-foreground">帧</span>',
              '<span className="text-2xs text-faint-foreground">帧</span>')
s = s.replace('inline-block w-9 text-right tabular-nums', 'inline-block w-8 text-right tabular-nums')

# 大小 / 时间
s = s.replace('mono w-[10ch] text-[14px] whitespace-nowrap text-foreground',
              'mono w-[9ch] text-[12px] whitespace-nowrap text-foreground')
s = s.replace('className="mono shrink-0 text-[13.5px] whitespace-nowrap text-muted-foreground"',
              'className="mono shrink-0 text-[12px] whitespace-nowrap text-muted-foreground"')

# 图标
s = s.replace('className="grid h-8 w-8 place-items-center rounded text-muted-foreground opacity-0 transition-opacity group-hover:opacity-100 hover:bg-accent hover:text-primary focus-visible:opacity-100"',
              'className="grid h-7 w-7 place-items-center rounded text-faint-foreground opacity-0 transition-opacity group-hover:opacity-100 hover:bg-accent hover:text-primary focus-visible:opacity-100"')
s = s.replace('className="grid h-8 w-8 place-items-center rounded text-muted-foreground opacity-0 transition-opacity group-hover:opacity-100 hover:bg-danger/15 hover:text-danger focus-visible:opacity-100"',
              'className="grid h-7 w-7 place-items-center rounded text-faint-foreground opacity-0 transition-opacity group-hover:opacity-100 hover:bg-danger/15 hover:text-danger focus-visible:opacity-100"')
s = s.replace('<ExternalLink className="h-4 w-4" />', '<ExternalLink className="h-3.5 w-3.5" />')
s = s.replace('<Trash2 className="h-4 w-4" />', '<Trash2 className="h-3.5 w-3.5" />')

# 合计行
s = s.replace('flex items-center gap-5 border-t border-border px-4 py-2.5 text-xs text-faint-foreground',
              'flex items-center gap-4 border-t border-border px-3 py-2 text-2xs text-faint-foreground')

# 注解也还原
s = s.replace('''/**
 * 表格布局。
 *
 * **结构：左侧一组信息（名称→状态→内容），右侧一组元数据（大小→时间→操作），
 * 操作列贴住面板右缘。** 中间那片空白由 `flex:1` 撑开，它属于「两组信息之间
 * 的呼吸」，不是「表格没填满」—— 因为它两侧都有内容夹住。
 *
 * ★ 这一版踩过三个坑，全记下来：
 *
 * 1. 名称列给 `1fr` → 它吃掉 452px（内容只有 110px），把状态推到 x=723，
 *    看着像"状态和名称不相干"。
 * 2. 改成全部紧凑左对齐、不留弹性 → 操作列悬在 x=1083，右边硬空 404px，
 *    整张表像被切了一半。
 * 3. 字号 11–13px 太小 → 一屏 6 行数据看着像缩略图。
 *
 * 现在的取值：
 *   - 行高 56px（一屏 6 行 + 表头 + 合计，仍能全放）
 *   - 名称 15px / 状态 13px / 内容与大小 14px / 时间 13.5px
 *   - 最小字号 12px（`--text-2xs` 之外单独抬，见下方 className）
 */''',
'''/**
 * 表格列宽。全部按「最宽内容 + 少量余量」定，紧凑左对齐。
 *
 * ★ 踩过的两个坑：
 * 1. 名称列给 `1fr` → 吃掉 452px（内容只有 110px），把状态推到 x=723，
 *    看着像"状态和名称不相干"。
 * 2. 把两组信息推向左右两端（中间留 spacer）→ 中间出现 266px 死白。
 *
 * 现在：每列刚好装下最宽内容，列距 12px。右侧剩余空白是"表格比窗口窄"，
 * 属正常。
 */''')

p.write_text(s, encoding="utf-8")
print("restored")
