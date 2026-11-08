import pathlib
p = pathlib.Path("screens/Traces.tsx")
s = p.read_text(encoding="utf-8")

# 表头：grid -> flex
s = s.replace(
 'style={{ gridTemplateColumns: COLS }}\n        className="grid items-center gap-x-3 border-b border-border-strong bg-background/40 px-3 py-2 text-2xs font-medium tracking-[0.075em] text-faint-foreground uppercase"',
 'className="flex items-center gap-x-3 border-b border-border-strong bg-background/40 px-3 py-2 text-2xs font-medium tracking-[0.075em] text-faint-foreground uppercase"')

# 行：grid -> flex
s = s.replace(
 'style={{ gridTemplateColumns: COLS }}\n      className="group relative grid cursor-pointer items-center gap-x-3 border-b border-border/60 px-3 py-2.5 transition-colors last:border-b-0 hover:bg-accent focus-visible:bg-accent focus-visible:outline-none"',
 'className="group relative flex cursor-pointer items-center gap-x-3 border-b border-border/60 px-3 py-2.5 transition-colors last:border-b-0 hover:bg-accent focus-visible:bg-accent focus-visible:outline-none"')

p.write_text(s, encoding="utf-8")
print("ok")
