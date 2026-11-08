import pathlib
p = pathlib.Path("screens/Traces.tsx")
s = p.read_text(encoding="utf-8")
# 固定宽度列的 shrink-0 要保留（防止被压扁），但去掉 width 相关
s = s.replace('className="shrink-0">', 'className="min-w-0 shrink-0">')
p.write_text(s, encoding="utf-8")
print("ok")
