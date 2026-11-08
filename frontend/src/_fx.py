import pathlib, re
p = pathlib.Path("screens/Traces.tsx")
s = p.read_text(encoding="utf-8")

# 1) 数字容器改固定像素 + tabular-nums 保证等宽
s = s.replace(
 '<span className="inline-block w-[2.6ch] text-right text-foreground">',
 '<span className="inline-block w-7 text-right tabular-nums text-foreground">')
s = s.replace(
 '<span className="inline-block w-[3.2ch] text-right text-foreground">',
 '<span className="inline-block w-8 text-right tabular-nums text-foreground">')
s = s.replace(
 '<span className="inline-block w-[1.6ch] text-right text-foreground">',
 '<span className="inline-block w-4 text-right tabular-nums text-foreground">')

p.write_text(s, encoding="utf-8")
print("done")
