# -*- coding: utf-8 -*-
import shutil
from pathlib import Path

from docx import Document


in_path = Path(
    r"c:\Users\33426\Desktop\毕业设计各项资料汇总\进程材料汇总\毕业论文\论文改正\夏林_基于Web的视频监控管理系统设计与实现_毕业论文（设计）初稿20260402改.docx"
)
out_path = in_path.parent / (
    "夏林_基于Web的视频监控管理系统设计与实现_毕业论文（设计）"
    "初稿20260402改_新增WorkBuddy_Ollama_微信小程序模块_20260414.docx"
)

if not in_path.exists():
    raise FileNotFoundError(in_path)

shutil.copy2(in_path, out_path)
doc = Document(str(out_path))


def _find_index_by_exact_text(target: str) -> int:
    for i, p in enumerate(doc.paragraphs):
        if p.text.strip() == target:
            return i
    raise ValueError(f"anchor not found: {target}")


# Anchors/styles from original template
ack_idx = _find_index_by_exact_text("致  谢")
appendix_idx = _find_index_by_exact_text("附  录")
heading2_style = doc.paragraphs[_find_index_by_exact_text("后续研究与改进方向")].style
normal_style = doc.paragraphs[ack_idx - 2].style
ref_heading_idx = _find_index_by_exact_text("参考文献")
ref_style = doc.paragraphs[ref_heading_idx + 1].style


# Insert supplemental module section before "致  谢"
ack_anchor = doc.paragraphs[ack_idx]
added_body = [
    "WorkBuddy+Ollama+微信小程序模块补充",
    "在不改变原有设备接入、智能分析、告警治理与可视化调度流程的前提下，系统新增“WorkBuddy+Ollama+微信小程序”智能问答模块。该模块作为平台增量能力，面向值守人员提供自然语言检索与问答，不替代原有业务页面，而是补充“快速查询—辅助研判—联动处置”的交互路径。",
    "后端在Django侧新增AI代理接口，包括 /api/ai/context/、/api/ai/action/、/api/ai/chat/ 以及OpenAI兼容接口 /v1/chat/completions。模块通过统一鉴权与JSON协议封装监控上下文，在保持既有业务接口体系不变的情况下，为WorkBuddy及微信小程序提供标准化接入能力。模型侧采用Ollama本地服务并使用OpenAI兼容调用方式，便于在现有主机资源下快速部署与替换轻量模型[37]。",
    "业务数据流为：用户在WorkBuddy或微信小程序发起问题，服务端先按设备、事件与存储状态构建上下文快照，再根据问题类型调用动作接口（如设备状态、最近告警、存储统计），最后将上下文与问题一并提交至本地模型生成回复并返回前端。由此形成“监控事件数据—AI理解—移动端交互”的闭环，能够降低值守人员在多页面切换中的时间成本。",
    "在客户端侧，微信WorkBuddy小程序作为移动入口实现与Web端一致的问题表达方式和结果消费方式。通过复用平台统一接口，系统可在不改动原有监控页面结构的条件下，实现移动端AI问答扩展与后续功能迭代。微信小程序开发框架与接口能力为该移动端接入提供了稳定的实现基础[38]。",
]
for idx, text in enumerate(added_body):
    p = ack_anchor.insert_paragraph_before(text)
    p.style = heading2_style if idx == 0 else normal_style


# Insert 2 new references before "附  录"
appendix_anchor = doc.paragraphs[appendix_idx + len(added_body)]
r1 = appendix_anchor.insert_paragraph_before(
    "OLLAMA. Ollama Documentation[EB/OL]. [2026-04-14]. https://docs.ollama.com/."
)
r2 = appendix_anchor.insert_paragraph_before(
    "腾讯公司. 微信小程序开发文档[EB/OL]. [2026-04-14]. https://developers.weixin.qq.com/miniprogram/dev/framework/."
)
r1.style = ref_style
r2.style = ref_style

doc.save(str(out_path))


# Validation: ensure all original paragraphs remain unchanged and in order.
orig = Document(str(in_path))
new = Document(str(out_path))
orig_texts = [p.text for p in orig.paragraphs]
new_texts = [p.text for p in new.paragraphs]
j = 0
for t in orig_texts:
    while j < len(new_texts) and new_texts[j] != t:
        j += 1
    if j == len(new_texts):
        raise RuntimeError("original_content_sequence_not_preserved")
    j += 1

print("OUT", out_path)
print("ORIG_P", len(orig.paragraphs), "NEW_P", len(new.paragraphs))
print("CHECK", "original_content_sequence_preserved")
