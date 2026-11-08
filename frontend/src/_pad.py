import pathlib
p = pathlib.Path("screens/Traces.tsx")
s = p.read_text(encoding="utf-8")
# 表头与数据行：右侧留白从 12px 加到 28px
s = s.replace(
 'className="flex items-center gap-x-3 border-b border-border-strong bg-background/40 px-3 py-2',
 'className="flex items-center gap-x-3 border-b border-border-strong bg-background/40 py-2 pr-7 pl-3')
s = s.replace(
 'className="group relative flex cursor-pointer items-center gap-x-3 border-b border-border/60 px-3 py-2.5',
 'className="group relative flex cursor-pointer items-center gap-x-3 border-b border-border/60 py-2.5 pr-7 pl-3')
p.write_text(s, encoding="utf-8")
print("ok")
