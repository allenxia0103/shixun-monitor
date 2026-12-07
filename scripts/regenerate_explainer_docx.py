from __future__ import annotations

from datetime import datetime
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Pt


def find_material_dir(root: Path) -> Path:
    candidates = [p.parent for p in root.rglob("requirements.lock.txt") if p.is_file()]
    if not candidates:
        return root
    for cand in sorted(candidates, key=lambda x: len(str(x))):
        if (cand / "INSTALL_MANUAL.md").exists() or (cand / "THESIS_EXPERIMENT_FILE_MAPPING.md").exists():
            return cand
    return sorted(candidates, key=lambda x: len(str(x)))[0]


def read_text_auto(path: Path) -> str:
    data = path.read_bytes()
    for enc in ("utf-8-sig", "utf-16", "utf-16le", "utf-16be", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def read_requirements(path: Path) -> list[str]:
    if not path.exists():
        return []
    out: list[str] = []
    for line in read_text_auto(path).splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        out.append(s)
    return out


def set_run_font(run, zh_font: str = "微软雅黑", en_font: str = "Calibri", size: int = 11) -> None:
    run.font.name = en_font
    run.font.size = Pt(size)
    run._element.rPr.rFonts.set(qn("w:eastAsia"), zh_font)
    run._element.rPr.rFonts.set(qn("w:ascii"), en_font)
    run._element.rPr.rFonts.set(qn("w:hAnsi"), en_font)


def add_text(doc: Document, text: str, style: str | None = None, size: int = 11) -> None:
    p = doc.add_paragraph(style=style) if style else doc.add_paragraph()
    run = p.add_run(text)
    set_run_font(run, size=size)


def desc_for(rel: str) -> str:
    rel = rel.replace("\\", "/")

    explicit = {
        "manage.py": "Django 管理入口（迁移、启动、创建管理员账户等命令）。",
        "README.md": "项目总入口说明。",
        ".env.production.example": "生产环境变量模板（安全、鉴权、AI、Worker 参数）。",
        "requirements.txt": "核心依赖清单（部署必装）。",
        "requirements.optional.txt": "可选增强依赖清单。",
        "requirements.lock.txt": "完整锁定依赖清单（复现环境优先使用）。",
        "monitoring/settings.py": "系统全局配置中心（数据库、缓存、安全、AI、通道层等）。",
        "monitoring/urls.py": "总路由入口，挂载 web 页面和 api 接口。",
        "monitoring/asgi.py": "ASGI 入口，支持 HTTP + WebSocket。",
        "monitoring/wsgi.py": "WSGI 入口。",
        "api/urls.py": "REST API 路由定义。",
        "api/views.py": "核心 API 业务实现（设备、事件、GIS、存储、无人机、边缘、AI 等）。",
        "api/ai_proxy.py": "AI 代理模块（OpenAI 兼容调用与上下文拼装）。",
        "api/routing.py": "WebSocket 路由定义。",
        "api/consumers.py": "WebSocket 消费者（无人机实时遥测）。",
        "core/models.py": "核心业务数据模型（Device、Event、Recording、DroneTelemetry 等）。",
        "core/maintenance.py": "存储治理与维护逻辑（清理、修复、统计、证据链）。",
        "core/clipper.py": "录像裁剪与归档模块（ffmpeg 调用）。",
        "core/behavior.py": "行为识别与规则推断模块。",
        "core/video_anomaly.py": "时序异常检测模块。",
        "core/video_quality.py": "视频画质评估模块。",
        "core/management/commands/evaluate_system.py": "系统评估命令（性能/稳定性/P0 指标）。",
        "core/management/commands/regression_monitor.py": "长时回归监控命令（24h/72h）。",
        "core/management/commands/cleanup_storage.py": "存储清理命令。",
        "core/management/commands/maintenance.py": "维护任务调度命令。",
        "core/management/commands/backfill_event_evidence_chain.py": "历史事件证据链补全命令。",
        "web/urls.py": "前端页面路由定义。",
        "web/views.py": "页面渲染与交互逻辑。",
        "static/js/app.js": "前端主脚本（数据请求、页面刷新、地图与实时流）。",
        "static/css/main.css": "前端样式文件。",
        "tools/traffic_worker.py": "交通主 Worker（车牌检测/OCR/事件上报）。",
        "tools/traffic_analytics_worker.py": "交通统计 Worker（车流、超速、违停）。",
        "tools/traffic_overlay_server.py": "交通叠加流服务（/capture /stream /state）。",
        "tools/environment_worker.py": "环境 Worker（火焰/烟雾/温度异常/叠加流）。",
        "tools/personnel_worker.py": "人员 Worker（入侵/摔倒/出入/人脸与轨迹特征）。",
        "tools/video_capture_server.py": "测试视频转抓拍服务（对外统一 /capture）。",
        "tools/temp_mock_server.py": "温度模拟服务。",
        "tools/image_pipeline.py": "图像增强管线（gamma、CLAHE、降噪、锐化）。",
        "tools/model_utils.py": "模型 profile 与模型路径解析工具。",
        "tools/env_loader.py": "Worker 侧 .env 加载工具。",
        "tools/run_maintenance.ps1": "PowerShell 维护执行脚本。",
        "tools/haarcascade_frontalface_default.xml": "OpenCV 人脸级联模型文件。",
        "esp32_cam/boot.py": "ESP32-CAM 启动联网脚本。",
        "esp32_cam/main.py": "ESP32-CAM 主程序（输出 /stream 和 /capture）。",
        "scripts/run_all.bat": "一键启动全系统脚本。",
        "scripts/run_all_lite.bat": "轻量模式一键启动脚本。",
        "scripts/run_all_full.bat": "全功能模式一键启动脚本。",
        "scripts/run_test.bat": "测试视频模式启动入口。",
        "scripts/run_real.bat": "真实摄像头模式启动入口。",
        "scripts/run_hybrid.bat": "混合模式启动入口。",
        "scripts/run_server.bat": "仅启动 Django 服务。",
        "scripts/package_deploy.ps1": "可部署源码打包脚本。",
        "models/model_profiles.json": "模型 profile 参数配置。",
        "data/china_admin_index.json": "GIS 本地行政区索引数据。",
    }
    if rel in explicit:
        return explicit[rel]

    if rel.startswith("core/migrations/"):
        return "数据库迁移脚本（用于创建或调整表结构）。"
    if rel.startswith("templates/"):
        return f"{Path(rel).stem} 页面模板。"
    if rel.endswith("/__init__.py"):
        return "包初始化文件。"
    if rel.endswith(".py"):
        return "Python 模块文件。"
    if rel.endswith(".html"):
        return "HTML 模板文件。"
    if rel.endswith(".js"):
        return "JavaScript 脚本文件。"
    if rel.endswith(".css"):
        return "CSS 样式文件。"
    if rel.endswith(".bat"):
        return "Windows 启动或测试脚本。"
    if rel.endswith(".ps1"):
        return "PowerShell 运维脚本。"
    if rel.endswith(".json"):
        return "JSON 配置/数据文件。"
    if rel.endswith(".xml"):
        return "XML 资源文件。"
    if rel.endswith(".exe"):
        return "可执行程序文件。"
    if rel.endswith(".txt"):
        return "文本说明文件。"
    return "程序相关文件。"


def list_files_safe(root: Path, rel_dir: str, patterns: list[str]) -> list[str]:
    base = root / rel_dir
    if not base.exists():
        return []
    out: list[str] = []
    for pat in patterns:
        for p in base.rglob(pat):
            if not p.is_file():
                continue
            rel = str(p.relative_to(root)).replace("\\", "/")
            if "__pycache__/" in rel:
                continue
            if rel.startswith("tools/ffmpeg/doc/"):
                continue
            out.append(rel)
    return sorted(set(out))


def build_sections(root: Path) -> list[tuple[str, list[str]]]:
    sections: list[tuple[str, list[str]]] = []

    root_files = [f for f in [
        "manage.py",
        "README.md",
        ".env.production.example",
        "requirements.txt",
        "requirements.optional.txt",
        "requirements.lock.txt",
    ] if (root / f).exists()]
    sections.append(("根目录核心文件", root_files))

    sections.append(("Django 工程配置（monitoring）", list_files_safe(root, "monitoring", ["*.py"])))
    sections.append(("API 层（api）", list_files_safe(root, "api", ["*.py"])))
    sections.append(("核心领域层（core）", list_files_safe(root, "core", ["*.py"])))
    sections.append(("页面层（web）", list_files_safe(root, "web", ["*.py"])))
    sections.append(("前端模板（templates）", list_files_safe(root, "templates", ["*.html"])))
    sections.append(("前端静态资源（static）", list_files_safe(root, "static", ["*.js", "*.css"])))
    sections.append((
        "智能分析与辅助服务（tools）",
        list_files_safe(root, "tools", ["*.py", "*.ps1", "*.xml", "*.txt", "*.exe"]),
    ))
    sections.append(("设备端程序（esp32_cam）", list_files_safe(root, "esp32_cam", ["*.py"])))
    sections.append(("启动与运维脚本（scripts）", list_files_safe(root, "scripts", ["*.py", "*.bat", "*.ps1"])))
    sections.append(("历史与扩展脚本（legacy_scripts）", list_files_safe(root, "legacy_scripts", ["*.py", "*.bat"])))

    model_data_files = [f for f in [
        "models/model_profiles.json",
        "data/china_admin_index.json",
    ] if (root / f).exists()]
    sections.append(("模型与数据配置", model_data_files))
    return sections


def build_experiment_mapping() -> list[tuple[str, list[str]]]:
    return [
        ("功能测试：设备接入与事件闭环", [
            "api/views.py（devices、heartbeat、event_report、events、event_resolve）",
            "core/models.py（Device、Event）",
            "web/views.py / templates/devices.html / templates/alerts.html",
        ]),
        ("车辆分析实验：车牌、车流、超速、违停", [
            "tools/traffic_worker.py（车牌检测 + OCR + 上报）",
            "tools/traffic_analytics_worker.py（车流/超速/违停统计）",
            "tools/traffic_overlay_server.py（叠加流）",
            "api/views.py（traffic_stats、traffic_live、traffic/overlay/*）",
        ]),
        ("环境分析实验：火焰、烟雾、温度异常", [
            "tools/environment_worker.py",
            "api/views.py（environment_live、environment/overlay/*、temperature/*）",
            "core/models.py（EnvConfig、TemperatureReading）",
        ]),
        ("人员分析实验：入侵、摔倒、出入、人脸", [
            "tools/personnel_worker.py",
            "api/views.py（personnel_live、personnel/overlay/*、personnel/reid/search）",
            "core/models.py（PersonTrackFeature）",
        ]),
        ("GIS 联动实验：空间分布与定位", [
            "api/views.py（gis_event_distribution、gis/location-*）",
            "static/js/app.js（地图渲染）",
            "data/china_admin_index.json（本地索引数据）",
        ]),
        ("存储治理实验：归档、清理、统计", [
            "core/clipper.py",
            "core/maintenance.py",
            "api/views.py（recordings、recordings/stats、storage/cleanup）",
            "core/models.py（Recording）",
        ]),
        ("导出验签实验：证据完整性", [
            "api/views.py（events_export、events_export_verify_signature）",
            "legacy_scripts/verify_export_signature.py",
            "core/maintenance.py（证据链补全）",
        ]),
        ("接口自动化测试实验", [
            "api/tests.py",
            "web/tests.py",
            "core/tests.py",
        ]),
        ("性能评估实验", [
            "core/management/commands/evaluate_system.py",
            "legacy_scripts/run_p0_metrics.bat",
        ]),
        ("稳定性回归实验（24h/72h）", [
            "core/management/commands/regression_monitor.py",
            "legacy_scripts/run_regression_24h.bat",
            "legacy_scripts/run_regression_72h.bat",
        ]),
        ("参数热更新实验", [
            "api/views.py（worker_config、worker_config_apply_feedback）",
            "core/models.py（WorkerConfig）",
            "tools/traffic_worker.py / tools/environment_worker.py / tools/personnel_worker.py（周期拉取配置）",
        ]),
        ("运行态监控实验：模块健康与质量告警", [
            "api/views.py（module_runtime、quality_runtime、edge/*）",
            "core/models.py（EdgeNode、EdgeNodeAlert、IngestSecurityCheckLog）",
        ]),
        ("无人机扩展实验（如论文第 7 章）", [
            "api/views.py（drone/*）",
            "api/consumers.py + api/routing.py（WebSocket 实时通道）",
            "core/models.py（DroneDevice、DroneTelemetry）",
            "legacy_scripts/drone_mqtt_bridge.py",
        ]),
    ]


def main() -> None:
    root = Path.cwd()
    material_dir = find_material_dir(root)
    output_docx = material_dir / "说明文档.docx"

    lock_deps = read_requirements(material_dir / "requirements.lock.txt")
    core_deps = read_requirements(material_dir / "requirements.txt")
    opt_deps = read_requirements(material_dir / "requirements.optional.txt")

    if lock_deps:
        all_deps = lock_deps
    else:
        seen = set()
        all_deps: list[str] = []
        for dep in core_deps + opt_deps:
            if dep not in seen:
                all_deps.append(dep)
                seen.add(dep)

    sections = build_sections(root)
    experiments = build_experiment_mapping()
    python_version = "3.11.9（建议 3.11.x）"

    doc = Document()

    # 统一设置默认样式字体，避免中文显示为问号/方块。
    normal = doc.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(11)
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")

    for style_name in ("Heading 1", "Heading 2", "Heading 3", "List Paragraph"):
        if style_name in doc.styles:
            st = doc.styles[style_name]
            st.font.name = "Calibri"
            st._element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")

    add_text(doc, "视频监控管理系统说明文档", style="Heading 1", size=16)
    add_text(doc, f"生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    add_text(doc, "文档内容包括：")
    add_text(doc, "1. 每个程序文件作用说明", style="List Number")
    add_text(doc, "2. 论文实验与程序文件对应关系", style="List Number")
    add_text(doc, "3. 安装手册（Python 版本与所有依赖库）", style="List Number")

    add_text(doc, "一、每个程序文件作用说明", style="Heading 2", size=13)
    for sec_name, files in sections:
        add_text(doc, sec_name, style="Heading 3", size=12)
        for rel in files:
            add_text(doc, f"{rel}：{desc_for(rel)}", style="List Bullet")

    add_text(doc, "二、论文实验与程序文件对应关系", style="Heading 2", size=13)
    for exp_name, refs in experiments:
        add_text(doc, exp_name, style="Heading 3", size=12)
        for ref in refs:
            add_text(doc, ref, style="List Bullet")

    add_text(doc, "三、安装手册（部署到另一台电脑）", style="Heading 2", size=13)
    add_text(doc, "3.1 Python 版本", style="Heading 3", size=12)
    add_text(doc, f"推荐 Python 版本：{python_version}")

    add_text(doc, "3.2 依赖库清单（全部）", style="Heading 3", size=12)
    if all_deps:
        for dep in all_deps:
            add_text(doc, dep, style="List Bullet")
    else:
        add_text(doc, "未找到依赖文件，请检查 requirements.lock.txt / requirements.txt。")

    add_text(doc, "3.3 安装命令（Windows）", style="Heading 3", size=12)
    add_text(doc, "python -m venv .venv-traffic")
    add_text(doc, ".\\.venv-traffic\\Scripts\\activate")
    add_text(doc, "python -m pip install --upgrade pip")
    add_text(doc, "pip install -r requirements.txt")
    add_text(doc, "如需完全复现旧环境，可执行：pip install -r requirements.lock.txt")
    add_text(doc, "如需扩展能力，可执行：pip install -r requirements.optional.txt")

    add_text(doc, "3.4 启动方式（示例）", style="Heading 3", size=12)
    add_text(doc, "全系统一键启动（轻量模式）：scripts\\run_all_lite.bat")
    add_text(doc, "测试视频模式：scripts\\run_test.bat")
    add_text(doc, "真实摄像头模式：scripts\\run_real.bat")

    add_text(doc, "附：文件位置", style="Heading 2", size=13)
    add_text(doc, f"本 Word 文件路径：{output_docx}")

    saved_path = output_docx
    try:
        doc.save(output_docx)
    except PermissionError:
        saved_path = output_docx.with_name("说明文档_修复版.docx")
        doc.save(saved_path)
        print("原文件正在被占用，已输出修复版文件。")
    print(f"OK: {saved_path}")
    print(f"sections={len(sections)} files={sum(len(x[1]) for x in sections)} deps={len(all_deps)}")


if __name__ == "__main__":
    main()
