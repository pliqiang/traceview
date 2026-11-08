import pathlib, re
s = pathlib.Path("c-tufte.html").read_text(encoding="utf-8")
i = s.find("b4a30bc5")
print(s[i-500:i+700])
