# C 声称「主行是文件身份，副行是可复制的 8 位标识，用途不同所以不冗余」
# 核对：同一行里 b4a30bc5 到底出现几次？
import pathlib, re
s = pathlib.Path("c-tufte.html").read_text(encoding="utf-8")
m = re.search(r'<div class="namebox".*?</div></div>', s, re.S)
blk = m.group(0)
print("该行 namebox 内容：")
print(blk[:400])
print()
print("b4a30bc5 在该行出现次数:", blk.count("b4a30bc5"))
print("a80fab0e（完整 sha 中段）出现次数:", blk.count("a80fab0e"))
