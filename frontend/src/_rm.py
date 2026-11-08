import pathlib
p = pathlib.Path("screens/Traces.tsx")
s = p.read_text(encoding="utf-8")

# 删掉表头里的 spacer
s = s.replace('''        {/* ★ 中间空白由这个 spacer 承担。给某一列 1fr 都会让它在右侧
            留出一大片空白，看起来像"内容没填满"。 */}
        <span className="min-w-0 flex-1" />

''', "")

# 删掉数据行里的 spacer
s = s.replace('''
      {/* ★ 中间空白：两组信息分别贴住左右，中间空着就是空着 */}
      <span className="min-w-0 flex-1" />
''', "")

p.write_text(s, encoding="utf-8")
print("remaining flex-1:", s.count('className="flex-1"'))
