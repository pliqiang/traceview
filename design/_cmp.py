import pathlib, re
# 对比三版对"名称列"的处理
for f, label in [("a-bauhaus.html","A"),("b-benchmark.html","B"),("c-tufte.html","C"),("merged.html","融合")]:
    s = pathlib.Path(f).read_text(encoding="utf-8")
    # 取第一行名称区域文本
    i = s.find("b4a30bc5")
    seg = s[max(0,i-200):i+400]
    txt = re.sub(r'<[^>]+>', ' ', seg)
    txt = " ".join(txt.split())
    print(f"{label:4} | {txt[:120]}")
    print()
