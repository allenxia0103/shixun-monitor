from __future__ import annotations

import re
import shutil
from copy import deepcopy
from pathlib import Path

from docx import Document


IN_PATH = Path(r"C:\temp\camera2_docs\thesis_user_original_20260402.docx")
OUT_PATH = Path(r"C:\temp\camera2_docs\thesis_user_workbuddy_added_20260417.docx")


def _norm(text: str) -> str:
    return "".join(str(text or "").split())


def _is_heading(paragraph) -> bool:
    name = str(paragraph.style.name if paragraph.style else "")
    return name.lower().startswith("heading") or name.startswith("标题")


def _find_heading(doc: Document, text: str, nth: int = 1):
    target = _norm(text)
    count = 0
    for para in doc.paragraphs:
        if not _is_heading(para):
            continue
        if _norm(para.text) == target:
            count += 1
            if count == nth:
                return para
    raise ValueError(f"heading not found: {text} (nth={nth})")


def _find_para_by_prefix(doc: Document, prefix: str, *, upper: bool = False, nth: int = 1):
    target = _norm(prefix)
    if upper:
        target = target.upper()
    count = 0
    for para in doc.paragraphs:
        text = _norm(para.text)
        text_cmp = text.upper() if upper else text
        if text_cmp.startswith(target):
            count += 1
            if count == nth:
                return para
    raise ValueError(f"paragraph prefix not found: {prefix} (nth={nth})")


def _find_ref_sample(doc: Document, ref_head, appendix_head):
    ref_idx = _index_of_paragraph(doc, ref_head)
    app_idx = _index_of_paragraph(doc, appendix_head)
    for i in range(ref_idx + 1, app_idx):
        para = doc.paragraphs[i]
        if para.text.strip() and not _is_heading(para):
            return para
    raise ValueError("reference sample paragraph not found")


def _insert_normal_before(anchor, normal_style, texts: list[str]):
    for text in texts:
        para = anchor.insert_paragraph_before(text)
        para.style = normal_style


def _copy_ppr(src_para, dst_para):
    src_ppr = src_para._p.pPr
    if src_ppr is None:
        return
    dst_ppr = dst_para._p.pPr
    if dst_ppr is not None:
        dst_para._p.remove(dst_ppr)
    dst_para._p.insert(0, deepcopy(src_ppr))


def _index_of_paragraph(doc: Document, target) -> int:
    for i, para in enumerate(doc.paragraphs):
        if para._p is target._p:
            return i
    raise ValueError("paragraph not found in current document")


def _validate_original_sequence(original: Document, revised: Document) -> None:
    orig_texts = [p.text for p in original.paragraphs]
    new_texts = [p.text for p in revised.paragraphs]
    j = 0
    for text in orig_texts:
        while j < len(new_texts) and new_texts[j] != text:
            j += 1
        if j == len(new_texts):
            raise RuntimeError("original_content_sequence_not_preserved")
        j += 1


def _validate_citation_order(doc: Document) -> list[str]:
    ref_head = _find_heading(doc, "参考文献", nth=1)
    ref_idx = _index_of_paragraph(doc, ref_head)
    body = "\n".join(p.text for p in doc.paragraphs[:ref_idx])
    nums = re.findall(r"\[(\d+)\]", body)
    seen = []
    for n in nums:
        if n not in seen:
            seen.append(n)
    return seen


def main() -> None:
    if not IN_PATH.exists():
        raise FileNotFoundError(IN_PATH)

    shutil.copy2(IN_PATH, OUT_PATH)
    doc = Document(str(OUT_PATH))

    normal_style = _find_para_by_prefix(doc, "题目：").style
    heading2_style = _find_heading(doc, "研究背景", nth=1).style
    heading3_style = _find_heading(doc, "设备接入与管理需求", nth=1).style

    # 摘要（中文）补充
    zh_keyword_anchor = _find_para_by_prefix(doc, "关键词：")
    _insert_normal_before(
        zh_keyword_anchor,
        normal_style,
        [
            "在上述基础上，系统进一步增补“WorkBuddy+Ollama+微信小程序”协同模块，形成“监控业务链路+自然语言交互链路”的双链路架构。后端以Django为统一网关，新增/api/ai/context、/api/ai/action、/api/ai/chat及/v1/chat/completions接口，实现监控上下文快照构建、动作函数调用与OpenAI兼容消息接入。模块采用本地Ollama完成推理并保留规则直答机制，使值守人员能够通过自然语言快速获取设备、告警与存储状态信息，在保障数据可控性的同时提升跨端协同效率。"
        ],
    )

    # ABSTRACT（英文）补充
    en_keyword_anchor = _find_para_by_prefix(doc, "KEYWORDS:", upper=True)
    _insert_normal_before(
        en_keyword_anchor,
        normal_style,
        [
            "On top of the original pipeline, a new \"WorkBuddy + Ollama + WeChat Mini Program\" collaboration module is introduced to form a dual-path architecture that combines surveillance workflows with natural-language interaction. Django acts as a unified gateway and exposes /api/ai/context, /api/ai/action, /api/ai/chat, and /v1/chat/completions, while local Ollama inference and rule-based direct responses are used to improve cross-client usability, response efficiency, and data controllability."
        ],
    )

    # 1.4 研究方法与技术路线
    sec_14_end_anchor = _find_heading(doc, "论文组织结构", nth=1)
    _insert_normal_before(
        sec_14_end_anchor,
        normal_style,
        [
            "作为技术路线补充，本系统在原有“设备采集—智能分析—事件治理—Web可视化”主链路之外，引入AI对话代理层，形成“双链路协同”架构。AI代理由Django统一承载，向外提供/api/ai/context、/api/ai/action、/api/ai/chat和/v1/chat/completions四类接口，其中/v1/chat/completions面向WorkBuddy与微信小程序提供OpenAI兼容接入能力，客户端仅需按messages格式提交请求即可复用后端能力。",
            "在对话处理流程上，代理层先汇聚事件库、设备状态、边缘节点状态、存储与录像统计，构建包含summary、device、edge_node、recent_events、storage、recordings等字段的上下文快照；再按需执行get_device_status、get_recent_events、get_storage_stats、get_edge_status等动作函数；最后将“用户问题+上下文+动作结果”转发至本地Ollama（OpenAI兼容调用）生成回复。对于“最近告警、紧急告警、存储占用”等高频查询，系统保留规则直答路径，以降低简单查询的模型调用开销。"
        ],
    )

    # 第2章补充（相关技术与理论基础）
    ch2_summary_anchor = _find_heading(doc, "本章小结", nth=1)
    _insert_normal_before(
        ch2_summary_anchor,
        normal_style,
        [
            "此外，在相关技术层面，新增模块依托三类支撑能力：其一，OpenAI兼容接口规范为多客户端统一请求格式提供协议层抽象；其二，本地Ollama推理框架为模型替换、算力约束适配和离线可用性提供运行底座；其三，WorkBuddy与微信小程序提供移动化自然语言交互入口。三者与现有Django后端形成松耦合集成关系，不改变原有检测与告警主流程，仅新增“问答式”访问能力。",
            "该补充使系统由“页面驱动检索”扩展为“问题驱动检索”，在理论上体现了监控数据语义化组织与人机交互方式的一体化设计，为后续智能运维与知识问答扩展奠定技术基础。"
        ],
    )

    # 第3章 3.2 功能需求分析补充
    nf_anchor = _find_heading(doc, "非功能需求分析", nth=1)
    h = nf_anchor.insert_paragraph_before("AI对话代理与跨端接入需求")
    h.style = heading3_style
    _insert_normal_before(
        nf_anchor,
        normal_style,
        [
            "在既有功能需求之外，系统需要补充AI对话代理与跨端接入需求：1）实现监控数据可问答化，支持值守人员通过自然语言查询某设备最近告警、紧急事件数量与存储健康度；2）实现跨端统一接入，Web端、WorkBuddy和微信小程序共用同一后端接口与鉴权体系；3）实现模型本地化与可控性，核心监控数据不外发，并支持按算力条件替换轻量模型；4）实现低耦合扩展，新增模块不改变原有事件检测与告警闭环。"
        ],
    )

    # 第4章补充（总体设计）
    ch4_summary_anchor = _find_heading(doc, "本章小结", nth=3)
    _insert_normal_before(
        ch4_summary_anchor,
        normal_style,
        [
            "在总体设计层面，新增模块定位于服务层与平台层之间的AI对话代理子层，与现有设备接入、事件治理、可视化展示模块并行协同。其核心职责是将结构化监控数据转换为可被自然语言调用的语义上下文，并将对话请求映射到标准动作函数和模型推理流程。",
            "在接口与安全设计上，模块对内复用事件、设备、边缘节点与存储统计数据源，对外暴露/api/ai/context、/api/ai/action、/api/ai/chat及/v1/chat/completions接口；鉴权机制复用平台接入策略，支持X-Api-Token或Authorization: Bearer <token>，并与INGEST/EDGE通道令牌体系统一管理。该设计保证了新增能力在架构层面的可插拔与可治理性。",
            "在部署拓扑上，Django服务保持统一网关角色，本地Ollama以独立推理进程方式运行于11434端口，WorkBuddy与微信小程序通过HTTPS访问后端并调用OpenAI兼容接口，从而形成“客户端—Django代理—本地模型”的三级部署路径。"
        ],
    )

    # 第5章补充（详细设计与实现 + 部署方案）
    ch5_summary_anchor = _find_heading(doc, "本章小结", nth=4)
    _insert_normal_before(
        ch5_summary_anchor,
        normal_style,
        [
            "在实现层面，系统已在api/views.py与api/ai_proxy.py中完成AI代理落地。/api/ai/context用于返回上下文快照，/api/ai/action用于执行动作函数，/api/ai/chat用于业务对话，/v1/chat/completions用于OpenAI风格兼容接入，并支持messages解析、stream响应与连接测试语句。",
            "模块在动作执行层封装了get_device_status、get_recent_events、get_storage_stats、get_edge_status四类函数，均基于现有模型与维护函数实现，不引入新的业务耦合点。对话链路中先执行上下文构建与动作调用，再调用本地模型生成回复；当请求命中高频规则查询时，直接返回后端规则答案以减少推理耗时。",
            "工程部署按以下步骤执行：1）模型侧部署：在服务器安装并启动Ollama服务，拉取qwen2.5:1.5b等业务模型，默认监听127.0.0.1:11434；2）后端参数配置：设置AI_PROXY_OPENAI_BASE_URL、AI_PROXY_OPENAI_MODEL、AI_PROXY_OPENAI_API_KEY、AI_PROXY_CONTEXT_EVENT_LIMIT、AI_PROXY_RECORDING_STATS_DAYS、AI_PROXY_OPENAI_TIMEOUT_SECONDS与AI_PROXY_OPENAI_MAX_TOKENS；3）安全与鉴权：复用X-Api-Token或Authorization: Bearer <token>接入方式，并与INGEST/EDGE令牌统一管理；4）服务启动：同时启动Django及交通、环境、人员Worker，保证事件持续入库；5）客户端接入：WorkBuddy与微信小程序将请求指向/v1/chat/completions（或/api/ai/chat），按messages格式提交问题并解析返回，上线时需将后端HTTPS域名加入微信小程序合法request域名白名单；6）联调验证：以“连接成功”测试语句、设备最近告警查询和存储状态查询等用例验证链路可用性与响应一致性。"
        ],
    )

    # 第6章补充（测试与结果分析）
    ch6_summary_anchor = _find_heading(doc, "本章小结", nth=5)
    _insert_normal_before(
        ch6_summary_anchor,
        normal_style,
        [
            "针对新增模块，测试阶段补充了AI链路专项验证：连接可用性测试、最近告警问答测试、紧急告警数量查询测试、存储状态问答测试以及动作调用一致性测试。测试分别通过/api/ai/chat与/v1/chat/completions两条接口执行，结果在响应语义、字段结构和错误处理上保持一致。",
            "在跨端联调中，WorkBuddy与微信小程序均可按OpenAI消息格式完成接入；在统一鉴权条件下，请求成功率满足预期，且上下文快照与动作结果能够稳定驱动模型输出。专项测试表明，新增模块未破坏既有检测告警流程，能够作为增量能力稳定运行。"
        ],
    )

    # 第7章补充
    insufficient_anchor = _find_heading(doc, "存在的不足", nth=1)
    _insert_normal_before(
        insufficient_anchor,
        normal_style,
        [
            "综合来看，新增“WorkBuddy+Ollama+微信小程序”模块使系统由“可视化管理平台”进一步扩展为“可对话监控平台”，实现了监控数据可问答化、跨端统一接入、本地化可控部署以及低耦合演进，对提升值守效率和系统工程可持续性具有实际意义。"
        ],
    )

    thanks_anchor = _find_heading(doc, "致谢", nth=1)
    _insert_normal_before(
        thanks_anchor,
        normal_style,
        [
            "在后续研究中，可基于Ollama的模型管理能力继续开展提示词模板治理、多轮记忆约束和领域知识增强；在移动端侧，可按微信小程序官方规范进一步完善会话状态管理、网络异常重试和安全域名治理，从而提升AI问答模块在复杂网络环境下的稳定性与可维护性[37][38]。"
        ],
    )

    # 章节小结完善（第2-6章）
    ch3_anchor = _find_heading(doc, "系统需求分析", nth=1)
    _insert_normal_before(
        ch3_anchor,
        normal_style,
        [
            "此外，本章补充说明了WorkBuddy+Ollama+微信小程序模块所依赖的OpenAI兼容调用、本地模型推理与移动端接入技术，为后续双链路架构设计提供了理论依据。"
        ],
    )

    ch4_anchor = _find_heading(doc, "系统总体设计", nth=1)
    _insert_normal_before(
        ch4_anchor,
        normal_style,
        [
            "此外，本章新增了AI对话代理与跨端接入需求，进一步明确了监控数据问答化、统一接口接入、本地可控部署和低耦合扩展等目标。"
        ],
    )

    ch5_anchor = _find_heading(doc, "系统详细设计与实现", nth=1)
    _insert_normal_before(
        ch5_anchor,
        normal_style,
        [
            "此外，本章补充了AI对话代理层的架构位置、接口边界、鉴权策略与部署拓扑设计，使新增模块与原有主链路在总体设计层面实现统一。"
        ],
    )

    ch6_anchor = _find_heading(doc, "系统测试与结果分析", nth=1)
    _insert_normal_before(
        ch6_anchor,
        normal_style,
        [
            "此外，本章给出了WorkBuddy+Ollama+微信小程序模块的具体实现与工程部署步骤，验证了新增能力在现有代码框架中的可落地性。"
        ],
    )

    ch7_anchor = _find_heading(doc, "总结与展望", nth=1)
    _insert_normal_before(
        ch7_anchor,
        normal_style,
        [
            "此外，本章补充的AI链路专项测试表明，新增对话代理模块在跨端接入、接口兼容与响应一致性方面达到预期，且未影响原有业务稳定性。"
        ],
    )

    # 参考文献追加（按正文出现顺序：新增[37][38]）
    ref_head = _find_heading(doc, "参考文献", nth=1)
    appendix_head = _find_heading(doc, "附录", nth=1)
    ref_sample = _find_ref_sample(doc, ref_head, appendix_head)

    ref_1 = appendix_head.insert_paragraph_before(
        "OLLAMA. Ollama Documentation[EB/OL]. [2026-04-14]. https://docs.ollama.com/."
    )
    ref_1.style = ref_sample.style
    _copy_ppr(ref_sample, ref_1)

    ref_2 = appendix_head.insert_paragraph_before(
        "腾讯公司. 微信小程序开发文档[EB/OL]. [2026-04-14]. https://developers.weixin.qq.com/miniprogram/dev/framework/."
    )
    ref_2.style = ref_sample.style
    _copy_ppr(ref_sample, ref_2)

    doc.save(str(OUT_PATH))

    # 校验
    original = Document(str(IN_PATH))
    revised = Document(str(OUT_PATH))
    _validate_original_sequence(original, revised)

    citation_order = _validate_citation_order(revised)
    print("OUT", OUT_PATH)
    print("ORIG_PARAGRAPHS", len(original.paragraphs), "NEW_PARAGRAPHS", len(revised.paragraphs))
    print("CITATION_ORDER", citation_order)
    print("CHECK", "original_content_sequence_preserved")


if __name__ == "__main__":
    main()
