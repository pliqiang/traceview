import pathlib, re
s = pathlib.Path("c-tufte.html").read_text(encoding="utf-8")
# 看它的名称列实际渲染什么
for m in list(re.finditer(r'<td[^>]*class="[^"]*c-name[^"]*"[^>]*>(.*?)</td>', s, re.S))[:3]:
    print(m.group(1).strip()[:300])
    print("---")
