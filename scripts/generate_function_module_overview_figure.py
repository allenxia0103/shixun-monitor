import os

import matplotlib.pyplot as plt
from matplotlib import font_manager as fm
from matplotlib.patches import FancyArrowPatch, Rectangle


def _setup_font() -> None:
    candidates = [
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/simsun.ttc",
    ]
    for path in candidates:
        if os.path.exists(path):
            fm.fontManager.addfont(path)
            name = fm.FontProperties(fname=path).get_name()
            plt.rcParams["font.family"] = name
            plt.rcParams["font.sans-serif"] = [name]
            break
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["svg.fonttype"] = "path"


def _box(ax, x: float, y: float, w: float, h: float, text: str, fs: float = 11.0, lw: float = 1.5, bold: bool = False) -> tuple[float, float, float, float]:
    ax.add_patch(Rectangle((x, y), w, h, linewidth=lw, edgecolor="#222222", facecolor="#f4f4f4"))
    ax.text(
        x + w / 2,
        y + h / 2,
        text,
        ha="center",
        va="center",
        fontsize=fs,
        color="#111111",
        fontweight="bold" if bold else "normal",
    )
    return (x, y, w, h)


def _arrow(ax, start: tuple[float, float], end: tuple[float, float], lw: float = 1.7, scale: int = 12) -> None:
    ax.add_patch(
        FancyArrowPatch(
            start,
            end,
            arrowstyle="-|>",
            mutation_scale=scale,
            linewidth=lw,
            color="#111111",
        )
    )


def generate() -> None:
    _setup_font()

    fig = plt.figure(figsize=(14, 9), dpi=300)
    ax = plt.gca()
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")

    ax.add_patch(Rectangle((0, 0), 1, 1, facecolor="#efefef", edgecolor="none"))
    ax.add_patch(Rectangle((0.03, 0.05), 0.94, 0.90, linewidth=1.8, edgecolor="#222222", facecolor="none"))

    title = _box(ax, 0.25, 0.90, 0.50, 0.045, "视频监控管理系统", fs=16, lw=1.7, bold=True)
    _arrow(ax, (0.50, title[1]), (0.50, 0.845), lw=1.6, scale=22)

    top_boxes = [
        _box(ax, 0.06, 0.74, 0.16, 0.09, "设备接入与心跳管理模块", fs=10.3),
        _box(ax, 0.24, 0.74, 0.16, 0.09, "无人机协同模块", fs=10.8),
        _box(ax, 0.42, 0.74, 0.16, 0.09, "交通分析模块", fs=11.0),
        _box(ax, 0.60, 0.74, 0.16, 0.09, "环境分析模块", fs=11.0),
        _box(ax, 0.78, 0.74, 0.16, 0.09, "人员分析模块", fs=11.0),
    ]

    upper_bus_y = 0.67
    ax.plot([0.14, 0.86], [upper_bus_y, upper_bus_y], color="#111111", linewidth=1.6)
    for bx, by, bw, _ in top_boxes:
        cx = bx + bw / 2
        _arrow(ax, (cx, by), (cx, upper_bus_y), lw=1.5, scale=13)

    event_box = _box(ax, 0.35, 0.51, 0.30, 0.12, "事件治理与规则引擎模块\n（统一 Event 主线）", fs=14.0, lw=1.8, bold=True)
    _arrow(ax, (0.50, upper_bus_y), (0.50, event_box[1] + event_box[3]), lw=1.8, scale=24)

    lower_bus_y = 0.41
    ax.plot([0.11, 0.89], [lower_bus_y, lower_bus_y], color="#111111", linewidth=1.6)
    _arrow(ax, (0.50, event_box[1]), (0.50, lower_bus_y), lw=1.8, scale=24)

    bottom_boxes = [
        _box(ax, 0.07, 0.21, 0.20, 0.09, "智能存储与证据链模块", fs=10.4),
        _box(ax, 0.30, 0.21, 0.20, 0.09, "GIS可视化调度模块", fs=10.6),
        _box(ax, 0.53, 0.21, 0.20, 0.09, "边缘节点与运行态监控模块", fs=9.9),
        _box(ax, 0.76, 0.21, 0.18, 0.09, "AI辅助模块", fs=11.0),
    ]

    for bx, by, bw, _ in bottom_boxes:
        cx = bx + bw / 2
        _arrow(ax, (cx, lower_bus_y), (cx, by + 0.09), lw=1.5, scale=13)

    ax.text(
        0.50,
        0.125,
        "数据采集与接入  →  智能分析与事件生成  →  事件治理与状态流转  →  存储沉淀、空间调度与智能交互",
        ha="center",
        va="center",
        fontsize=9.8,
        color="#222222",
    )

    note = Rectangle((0.06, 0.07), 0.88, 0.055, linewidth=1.2, edgecolor="#222222", facecolor="#f4f4f4")
    ax.add_patch(note)
    ax.text(
        0.50,
        0.097,
        "说明：模块设计遵循“单一职责、低耦合、高内聚”。上层负责感知与分析，中层负责统一治理，下层负责存储、调度、监控与AI交互。",
        ha="center",
        va="center",
        fontsize=9.2,
        color="#222222",
    )

    png_path = "docs/figures/system_function_module_overview_thesis.png"
    svg_path = "docs/figures/system_function_module_overview_thesis.svg"
    fig.savefig(png_path, dpi=300, bbox_inches="tight", facecolor="#efefef")
    fig.savefig(svg_path, bbox_inches="tight", facecolor="#efefef")
    print(png_path)
    print(svg_path)


if __name__ == "__main__":
    generate()
