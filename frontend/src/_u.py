import pathlib
p = pathlib.Path("screens/Traces.tsx")
s = p.read_text(encoding="utf-8")

# 三列数字统一按「最多 4 位」定宽 —— 这样同一行里的三个数字
# 左空一致（视觉间距统一），且所有行的纵向对齐也一致。
s = s.replace('w-7 text-right tabular-nums', 'w-8 text-right tabular-nums')   # 2 -> 3
s = s.replace('w-8 text-right tabular-nums text-foreground">\n          {num(trace.snapshot_count)}',
              'w-8 text-right tabular-nums text-foreground">\n          {num(trace.snapshot_count)}')
s = s.replace('w-4 text-right tabular-nums', 'w-8 text-right tabular-nums')

p.write_text(s, encoding="utf-8")
print("done")
