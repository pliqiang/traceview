import pathlib
p = pathlib.Path("screens/Traces.tsx")
s = p.read_text(encoding="utf-8")

# 两处 grid-template 换成 COLS
s = s.replace(
 'className="grid grid-cols-[minmax(0,1fr)_136px_236px_130px_170px_116px] items-center justify-between gap-x-4 border-b border-border-strong bg-background/40 px-3 py-2 text-2xs font-medium tracking-[0.075em] text-faint-foreground uppercase"',
 'style={{ gridTemplateColumns: COLS }}\n        className="grid items-center gap-x-3 border-b border-border-strong bg-background/40 px-3 py-2 text-2xs font-medium tracking-[0.075em] text-faint-foreground uppercase"')

s = s.replace(
 'className="group relative grid cursor-pointer grid-cols-[minmax(0,1fr)_136px_236px_130px_170px_116px] items-center justify-between gap-x-4 border-b border-border/60 px-3 py-2.5 transition-colors last:border-b-0 hover:bg-accent focus-visible:bg-accent focus-visible:outline-none"',
 'style={{ gridTemplateColumns: COLS }}\n      className="group relative grid cursor-pointer items-center gap-x-3 border-b border-border/60 px-3 py-2.5 transition-colors last:border-b-0 hover:bg-accent focus-visible:bg-accent focus-visible:outline-none"')

p.write_text(s, encoding="utf-8")
print("COLS 使用次数:", s.count("COLS"))
