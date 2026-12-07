import os

import matplotlib.pyplot as plt
from matplotlib import font_manager as fm
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch
import matplotlib.patheffects as pe


def _setup_font() -> None:
    candidates = [
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/simsun.ttc",
    ]
    for font_path in candidates:
        if os.path.exists(font_path):
            fm.fontManager.addfont(font_path)
            name = fm.FontProperties(fname=font_path).get_name()
            plt.rcParams["font.family"] = name
            plt.rcParams["font.sans-serif"] = [name]
            break
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["svg.fonttype"] = "path"


def _round_box(ax, x: float, y: float, w: float, h: float, fill: str, edge: str, lw: float = 1.1, shadow: bool = False):
    patch = FancyBboxPatch(
        (x, y),
        w,
        h,
        boxstyle="round,pad=0.006,rounding_size=0.01",
        linewidth=lw,
        edgecolor=edge,
        facecolor=fill,
    )
    if shadow:
        patch.set_path_effects([pe.SimplePatchShadow(offset=(1.1, -1.1), alpha=0.12), pe.Normal()])
    ax.add_patch(patch)
    return patch


def _add_label(ax, x: float, y: float, w: float, h: float, text: str, color: str = "#1f2b3d", size: float = 10.5, weight: str = "normal"):
    ax.text(x + w / 2, y + h / 2, text, ha="center", va="center", fontsize=size, color=color, fontweight=weight)


def _arrow(ax, start: tuple[float, float], end: tuple[float, float], text: str | None = None, dashed: bool = False, color: str = "#4c5b78"):
    arr = FancyArrowPatch(
        start,
        end,
        arrowstyle="-|>",
        mutation_scale=12,
        linewidth=1.4,
        linestyle="--" if dashed else "-",
        color=color,
    )
    ax.add_patch(arr)
    if text:
        cx = (start[0] + end[0]) / 2
        cy = (start[1] + end[1]) / 2
        ax.text(cx, cy + 0.014, text, ha="center", va="bottom", fontsize=8.8, color="#3f4d63")


def generate() -> None:
    _setup_font()

    fig = plt.figure(figsize=(16, 9), dpi=300)
    ax = plt.gca()
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")

    _round_box(ax, 0.01, 0.02, 0.98, 0.96, "#f8fbff", "#c8ced8", lw=0.8)
    ax.text(0.5, 0.962, "系统部署架构图（单机验证阶段与工程化升级路径）", ha="center", va="center", fontsize=21, color="#1d2a44", fontweight="bold")
    ax.text(0.5, 0.934, "当前：低成本单机闭环部署；后续：数据库/服务层/任务层/实时通道分阶段升级", ha="center", va="center", fontsize=11, color="#4e5d78")

    left_x, left_y, left_w, left_h = 0.04, 0.09, 0.60, 0.82
    right_x, right_y, right_w, right_h = 0.67, 0.09, 0.29, 0.82

    _round_box(ax, left_x, left_y, left_w, left_h, "#eef5ff", "#92a3be", shadow=True)
    _round_box(ax, right_x, right_y, right_w, right_h, "#f4f7fb", "#9aa6b8", shadow=True)

    _add_label(ax, left_x + 0.02, left_y + left_h - 0.052, 0.19, 0.038, "当前：单机部署（毕业设计）", color="white", size=10.4, weight="bold")
    _round_box(ax, left_x + 0.02, left_y + left_h - 0.052, 0.19, 0.038, "#4a79c9", "#4a79c9", lw=0.0)

    _add_label(ax, right_x + 0.02, right_y + right_h - 0.052, 0.16, 0.038, "后续：工程化升级", color="white", size=10.4, weight="bold")
    _round_box(ax, right_x + 0.02, right_y + right_h - 0.052, 0.16, 0.038, "#5d799f", "#5d799f", lw=0.0)

    ext_y = left_y + left_h - 0.145
    cam = _round_box(ax, left_x + 0.03, ext_y, 0.16, 0.075, "#ffffff", "#a8b4c6")
    browser = _round_box(ax, left_x + 0.23, ext_y, 0.16, 0.075, "#ffffff", "#a8b4c6")
    ops = _round_box(ax, left_x + 0.43, ext_y, 0.16, 0.075, "#ffffff", "#a8b4c6")
    _add_label(ax, *cam.get_bbox().bounds, "采集端设备\n固定摄像头 / ESP32-CAM", size=9.4)
    _add_label(ax, *browser.get_bbox().bounds, "Web值守终端\n浏览器访问", size=9.4)
    _add_label(ax, *ops.get_bbox().bounds, "运维配置端\n环境变量注入", size=9.4)

    host_x, host_y, host_w, host_h = left_x + 0.03, left_y + 0.07, 0.54, 0.58
    _round_box(ax, host_x, host_y, host_w, host_h, "#fbfdff", "#8f9db0", lw=1.2)
    _round_box(ax, host_x + 0.012, host_y + host_h - 0.048, 0.10, 0.033, "#405a82", "#405a82", lw=0.0)
    _add_label(ax, host_x + 0.012, host_y + host_h - 0.048, 0.10, 0.033, "单机主机", color="white", size=9.2, weight="bold")

    django = _round_box(ax, host_x + 0.02, host_y + 0.42, 0.50, 0.115, "#eaf2ff", "#90a7ca")
    _add_label(ax, *django.get_bbox().bounds, "Django 服务（manage.py runserver）\nAPI + Web 页面 + 事件治理入口", size=10.1)

    channels = _round_box(ax, host_x + 0.36, host_y + 0.436, 0.15, 0.056, "#f3eeff", "#a696cc")
    _add_label(ax, *channels.get_bbox().bounds, "Channels\nInMemory", size=8.8)

    workers = _round_box(ax, host_x + 0.02, host_y + 0.26, 0.50, 0.125, "#eafbf1", "#8fbeaa")
    _add_label(ax, host_x + 0.03, host_y + 0.355, 0.16, 0.02, "并行 Worker 进程", size=9.0, color="#2f7054", weight="bold")
    w1 = _round_box(ax, host_x + 0.03, host_y + 0.282, 0.15, 0.07, "#ffffff", "#a8b4c6", lw=0.9)
    w2 = _round_box(ax, host_x + 0.20, host_y + 0.282, 0.15, 0.07, "#ffffff", "#a8b4c6", lw=0.9)
    w3 = _round_box(ax, host_x + 0.37, host_y + 0.282, 0.15, 0.07, "#ffffff", "#a8b4c6", lw=0.9)
    _add_label(ax, *w1.get_bbox().bounds, "交通 Worker", size=9.0)
    _add_label(ax, *w2.get_bbox().bounds, "环境 Worker", size=9.0)
    _add_label(ax, *w3.get_bbox().bounds, "人员 Worker", size=9.0)

    sqlite = _round_box(ax, host_x + 0.02, host_y + 0.145, 0.24, 0.085, "#fff6e8", "#d0ab78")
    media = _round_box(ax, host_x + 0.28, host_y + 0.145, 0.24, 0.085, "#fff1f1", "#d2a7a7")
    _add_label(ax, *sqlite.get_bbox().bounds, "SQLite 数据库\n事件与配置持久化", size=9.2)
    _add_label(ax, *media.get_bbox().bounds, "media/ 媒体目录\n快照与录像归档", size=9.2)

    jobs = _round_box(ax, host_x + 0.02, host_y + 0.05, 0.50, 0.07, "#f4f6fa", "#b0b8c6")
    _add_label(ax, *jobs.get_bbox().bounds, "清理任务 + 修复任务：维持媒体与记录一致性", size=9.2)

    env = _round_box(ax, host_x + 0.02, host_y + 0.54, 0.50, 0.055, "#f3eeff", "#b0a0d1")
    _add_label(ax, *env.get_bbox().bounds, "环境变量：模型路径 / 阈值策略 / 鉴权令牌 / 签名开关 / 限流参数", size=8.7, color="#4b4568")

    _arrow(ax, (left_x + 0.11, ext_y), (host_x + 0.18, host_y + 0.385), "抓拍/检测任务")
    _arrow(ax, (left_x + 0.31, ext_y), (host_x + 0.20, host_y + 0.535), "HTTP 页面/API")
    _arrow(ax, (left_x + 0.51, ext_y), (host_x + 0.47, host_y + 0.565), "参数注入")

    _arrow(ax, (host_x + 0.27, host_y + 0.385), (host_x + 0.27, host_y + 0.42), "/api/event/ 上报")
    _arrow(ax, (host_x + 0.19, host_y + 0.42), (host_x + 0.14, host_y + 0.23), "事件写库")
    _arrow(ax, (host_x + 0.39, host_y + 0.385), (host_x + 0.40, host_y + 0.23), "快照/录像落盘")
    _arrow(ax, (host_x + 0.43, host_y + 0.49), (left_x + 0.31, ext_y + 0.074), "WebSocket 实时推送", dashed=True)

    card_h = 0.15
    gap = 0.045
    cards = [
        ("数据库层升级", "SQLite  →  MySQL / PostgreSQL\n提升并发能力与可靠性", "#fff6e8", "#d0ab78"),
        ("服务层升级", "runserver  →  Gunicorn/Uvicorn + Nginx\n增强访问稳定性与反向代理能力", "#eaf2ff", "#90a7ca"),
        ("任务层升级", "独立 Worker  →  进程守护 / 容器编排\n支持自动拉起与弹性扩缩", "#eafbf1", "#8fbeaa"),
        ("实时通道升级", "Channels InMemory  →  Redis Channel Layer\n提升实时消息分发能力", "#f3eeff", "#b0a0d1"),
    ]

    start_y = right_y + right_h - 0.17
    card_boxes = []
    for i, (title, desc, fill, edge) in enumerate(cards):
        y = start_y - i * (card_h + gap)
        card = _round_box(ax, right_x + 0.02, y, right_w - 0.04, card_h, fill, edge)
        _add_label(ax, right_x + 0.035, y + card_h - 0.05, 0.12, 0.03, title, size=9.5, weight="bold", color="#22344f")
        ax.text(right_x + 0.035, y + 0.037, desc, ha="left", va="bottom", fontsize=9.0, color="#2b3a52")
        card_boxes.append(card.get_bbox().bounds)

    sqlite_box = sqlite.get_bbox().bounds
    django_box = django.get_bbox().bounds
    worker_box = workers.get_bbox().bounds
    channels_box = channels.get_bbox().bounds

    _arrow(
        ax,
        (sqlite_box[0] + sqlite_box[2], sqlite_box[1] + sqlite_box[3] / 2),
        (card_boxes[0][0], card_boxes[0][1] + card_boxes[0][3] / 2),
    )
    _arrow(
        ax,
        (django_box[0] + django_box[2], django_box[1] + django_box[3] / 2),
        (card_boxes[1][0], card_boxes[1][1] + card_boxes[1][3] / 2),
    )
    _arrow(
        ax,
        (worker_box[0] + worker_box[2], worker_box[1] + worker_box[3] / 2),
        (card_boxes[2][0], card_boxes[2][1] + card_boxes[2][3] / 2),
    )
    _arrow(
        ax,
        (channels_box[0] + channels_box[2], channels_box[1] + channels_box[3] / 2),
        (card_boxes[3][0], card_boxes[3][1] + card_boxes[3][3] / 2),
    )

    ax.text(
        0.04,
        0.045,
        "当前部署形成“采集处理—事件上报—治理展示”本地闭环；通过四方向升级，可平滑过渡到多节点生产部署。",
        ha="left",
        va="center",
        fontsize=9.4,
        color="#5a667d",
    )

    png_path = "docs/figures/system_deployment_architecture_thesis.png"
    svg_path = "docs/figures/system_deployment_architecture_thesis.svg"
    fig.savefig(png_path, dpi=300, bbox_inches="tight", facecolor="white")
    fig.savefig(svg_path, bbox_inches="tight", facecolor="white")
    print(png_path)
    print(svg_path)


if __name__ == "__main__":
    generate()
