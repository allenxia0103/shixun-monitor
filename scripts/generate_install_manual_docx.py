from __future__ import annotations

from datetime import datetime
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Pt


def find_material_dir(root: Path) -> Path:
    # 优先找包含 INSTALL_MANUAL.md 的目录（通常是“材料文件”）
    candidates = [p.parent for p in root.rglob("INSTALL_MANUAL.md") if p.is_file()]
    if candidates:
        return sorted(candidates, key=lambda x: len(str(x)))[0]
    return root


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


def add_line(doc: Document, text: str, style: str | None = None, size: int = 11) -> None:
    p = doc.add_paragraph(style=style) if style else doc.add_paragraph()
    run = p.add_run(text)
    set_run_font(run, size=size)


def main() -> None:
    root = Path.cwd()
    material_dir = find_material_dir(root)
    out_file = material_dir / "说明文档.docx"

    # 依赖文件优先从“材料文件”目录读取
    lock_deps = read_requirements(material_dir / "requirements.lock.txt")
    core_deps = read_requirements(material_dir / "requirements.txt")
    opt_deps = read_requirements(material_dir / "requirements.optional.txt")

    if lock_deps:
        all_deps = lock_deps
    else:
        seen = set()
        all_deps = []
        for dep in core_deps + opt_deps:
            if dep not in seen:
                all_deps.append(dep)
                seen.add(dep)

    doc = Document()

    normal = doc.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(11)
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")

    for style_name in ("Heading 1", "Heading 2", "Heading 3", "List Paragraph"):
        if style_name in doc.styles:
            st = doc.styles[style_name]
            st.font.name = "Calibri"
            st._element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")

    add_line(doc, "视频监控管理系统安装手册", style="Heading 1", size=16)
    add_line(doc, f"生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    add_line(doc, "适用项目：camera2（Django + 多 Worker 视频监控系统）")

    add_line(doc, "一、运行环境要求", style="Heading 2", size=13)
    for item in [
        "操作系统（推荐）：Windows 10/11 x64",
        "操作系统（可选）：Linux x64",
        "Python 版本：3.11.9（建议 3.11.x）",
        "浏览器：Chrome / Edge 最新版",
        "内存建议：16GB 及以上（多 Worker 并行更稳定）",
        "磁盘建议：至少 20GB 可用空间",
    ]:
        add_line(doc, item, style="List Bullet")

    add_line(doc, "二、需要复制到新电脑的项目内容", style="Heading 2", size=13)
    add_line(doc, "1）必需目录", style="Heading 3", size=12)
    for item in [
        "monitoring/",
        "api/",
        "core/",
        "web/",
        "tools/",
        "templates/",
        "static/",
        "scripts/",
        "models/",
        "data/",
        "esp32_cam/（如需设备端）",
    ]:
        add_line(doc, item, style="List Bullet")

    add_line(doc, "2）必需文件", style="Heading 3", size=12)
    for item in [
        "manage.py",
        "requirements.txt",
        "requirements.optional.txt",
        "requirements.lock.txt",
        ".env.production.example",
        "README.md",
    ]:
        add_line(doc, item, style="List Bullet")

    add_line(doc, "三、依赖库清单", style="Heading 2", size=13)
    add_line(doc, "1）核心依赖（requirements.txt）", style="Heading 3", size=12)
    for dep in core_deps or ["（未检测到 requirements.txt，请检查文件位置）"]:
        add_line(doc, dep, style="List Bullet")

    add_line(doc, "2）可选依赖（requirements.optional.txt）", style="Heading 3", size=12)
    for dep in opt_deps or ["（未检测到 requirements.optional.txt）"]:
        add_line(doc, dep, style="List Bullet")

    add_line(doc, "3）完整锁定依赖（requirements.lock.txt）", style="Heading 3", size=12)
    add_line(doc, f"共 {len(all_deps)} 项依赖：", style="List Bullet")
    for dep in all_deps:
        add_line(doc, dep, style="List Bullet")

    add_line(doc, "四、安装步骤（Windows）", style="Heading 2", size=13)
    for cmd in [
        "python -m venv .venv-traffic",
        ".\\.venv-traffic\\Scripts\\activate",
        "python -m pip install --upgrade pip",
        "pip install -r requirements.txt",
        "（可选）pip install -r requirements.lock.txt",
        "（可选）pip install -r requirements.optional.txt",
    ]:
        add_line(doc, cmd, style="List Bullet")

    add_line(doc, "五、环境变量配置", style="Heading 2", size=13)
    add_line(doc, "复制模板：Copy-Item .env.production.example .env")
    for item in [
        "DJANGO_SECRET_KEY",
        "DJANGO_ALLOWED_HOSTS",
        "DJANGO_CSRF_TRUSTED_ORIGINS",
        "INGEST_API_TOKENS / EVENT_INGEST_TOKENS",
        "DRONE_INGEST_TOKENS / EDGE_INGEST_TOKENS",
        "INGEST_SIGNING_SECRET（启用签名时）",
        "AI_PROXY_OPENAI_API_KEY（启用 AI 代理时）",
        "摄像头参数（ESP32_CAM_IP、TRAFFIC_STREAM_URL 等）",
    ]:
        add_line(doc, item, style="List Bullet")

    add_line(doc, "六、数据库初始化", style="Heading 2", size=13)
    for cmd in [
        "python manage.py migrate",
        "python manage.py createsuperuser",
    ]:
        add_line(doc, cmd, style="List Bullet")

    add_line(doc, "七、启动方式", style="Heading 2", size=13)
    add_line(doc, "一键启动（推荐）：", style="Heading 3", size=12)
    for cmd in [
        "scripts\\run_all_lite.bat（轻量模式）",
        "scripts\\run_all_full.bat（全功能模式）",
        "scripts\\run_test.bat（测试视频模式）",
        "scripts\\run_real.bat（真实摄像头模式）",
    ]:
        add_line(doc, cmd, style="List Bullet")

    add_line(doc, "手动启动（调试）：", style="Heading 3", size=12)
    for cmd in [
        "python manage.py runserver 0.0.0.0:8000",
        "python tools\\traffic_worker.py",
        "python tools\\traffic_analytics_worker.py",
        "python tools\\traffic_overlay_server.py",
        "python tools\\environment_worker.py",
        "python tools\\personnel_worker.py",
    ]:
        add_line(doc, cmd, style="List Bullet")

    add_line(doc, "八、部署后验收", style="Heading 2", size=13)
    for item in [
        "访问 http://127.0.0.1:8000/ 和 /admin/ 正常",
        "API：/api/devices/、/api/events/、/api/module-runtime/ 有效返回",
        "交通/环境/人员页面可看到实时数据或测试视频",
        "告警与存储页面可看到事件与统计数据",
    ]:
        add_line(doc, item, style="List Bullet")

    add_line(doc, "九、常见问题", style="Heading 2", size=13)
    qa = [
        ("No module named cv2", "执行：pip install opencv-python"),
        ("Ultralytics YOLO not installed", "执行：pip install ultralytics"),
        ("Worker 无事件上报", "检查摄像头地址、Token、/api/event/ 可达性、模型路径"),
        ("地图不显示", "检查 AMAP_KEY 和 AMAP_WEB_KEY"),
        ("文档乱码", "确保文件以 UTF-8 编码生成，并在 Word/WPS 使用中文字体显示"),
    ]
    for title, fix in qa:
        add_line(doc, f"{title}：{fix}", style="List Bullet")

    add_line(doc, "十、文件输出位置", style="Heading 2", size=13)
    add_line(doc, str(out_file))

    saved_path = out_file
    try:
        doc.save(out_file)
    except PermissionError:
        saved_path = out_file.with_name("说明文档_安装手册版.docx")
        doc.save(saved_path)
        print("原目标文件被占用，已输出到备用文件。")

    print(f"OK: {saved_path}")


if __name__ == "__main__":
    main()

