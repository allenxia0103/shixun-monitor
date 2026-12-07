# -*- coding: utf-8 -*-
from pathlib import Path

from docx import Document


in_path = Path(
    r"c:\Users\33426\Desktop\毕业设计各项资料汇总\进程材料汇总\毕业论文\论文改正\夏林_基于Web的视频监控管理系统设计与实现_毕业论文（设计）初稿20260402改.docx"
)

doc = Document(str(in_path))
print("INPUT", in_path)
print("PARAGRAPHS", len(doc.paragraphs))
for i, para in enumerate(doc.paragraphs):
    text = para.text.strip()
    if not text:
        continue
    if text in {"参考文献", "致谢", "附录", "结  论"} or (text.startswith("第") and "章" in text[:12]):
        print(i, text, "|", para.style.name if para.style else "")

print("---- tail sample ----")
for i in range(340, len(doc.paragraphs)):
    para = doc.paragraphs[i]
    text = para.text.strip()
    if not text:
        continue
    style = para.style.name if para.style else ""
    print(f"{i:03d} [{style}] {text[:160]}")
