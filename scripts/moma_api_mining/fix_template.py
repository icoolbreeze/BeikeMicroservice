# -*- coding: utf-8 -*-
"""把 render_report.py 报告模板中的字面 {} 转义为 f-string 的 {{}}。"""
from pathlib import Path

p = Path(__file__).with_name("render_report.py")
t = p.read_text(encoding="utf-8")
start_marker = 'report = f"""'
end_marker = '\n"""\n\n(DOCS / "README.md")'
i = t.index(start_marker) + len(start_marker)
j = t.index(end_marker, i)
body = t[i:j]
body2 = body.replace("{}", "{{}}")
p.write_text(t[:i] + body2 + t[j:], encoding="utf-8")
print(f"replaced {body.count('{}')} literal brace pairs")
