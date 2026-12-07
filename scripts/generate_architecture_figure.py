import matplotlib.pyplot as plt
from matplotlib import font_manager as fm
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch
import matplotlib.patheffects as pe


def generate() -> None:
    font_path = "C:/Windows/Fonts/msyh.ttc"
    fm.fontManager.addfont(font_path)
    font_name = fm.FontProperties(fname=font_path).get_name()

    plt.rcParams["font.family"] = font_name
    plt.rcParams["font.sans-serif"] = [font_name]
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["svg.fonttype"] = "path"

    fig = plt.figure(figsize=(16, 9), dpi=300)
    ax = plt.gca()
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")

    bg = FancyBboxPatch(
        (0.01, 0.02),
        0.98,
        0.96,
        boxstyle="round,pad=0.008,rounding_size=0.01",
        linewidth=0.8,
        edgecolor="#C8CED8",
        facecolor="#F9FBFF",
    )
    ax.add_patch(bg)

    ax.text(
        0.5,
        0.965,
        "\u7cfb\u7edf\u603b\u4f53\u67b6\u6784\u56fe",
        ha="center",
        va="center",
        fontsize=22,
        fontweight="bold",
        color="#1D2A44",
    )
    ax.text(
        0.5,
        0.938,
        "\u8bbe\u5907\u63a5\u5165\u5c42 - \u5206\u6790\u6267\u884c\u5c42 - \u5e73\u53f0\u6cbb\u7406\u5c42 - \u5c55\u793a\u4ea4\u4e92\u5c42",
        ha="center",
        va="center",
        fontsize=11.5,
        color="#4E5D78",
    )

    main_x, main_w = 0.04, 0.70
    sec_x, sec_w = 0.77, 0.19
    layer_h = 0.18
    gap = 0.03
    y0 = 0.08

    layers = [
        (
            "\u8bbe\u5907\u63a5\u5165\u5c42",
            [
                "\u56fa\u5b9a\u6444\u50cf\u5934",
                "ESP32-CAM",
                "\u8fb9\u7f18\u8282\u70b9",
                "\u65e0\u4eba\u673a",
                "\u6293\u62cd\u4e0e\u6d41\u6a21\u5f0f\u5e76\u5b58",
                "\u5fc3\u8df3\u4e0a\u62a5/\u9274\u6743\u7b7e\u540d",
            ],
            "#EAF2FF",
            "#4A79C9",
            3,
        ),
        (
            "\u5206\u6790\u6267\u884c\u5c42",
            [
                "\u4ea4\u901a Worker",
                "\u73af\u5883 Worker",
                "\u4eba\u5458 Worker",
                "\u6293\u5e27\u4e0e\u9884\u5904\u7406",
                "\u68c0\u6d4b\u8bc6\u522b\u4e0e\u884c\u4e3a\u5224\u5b9a",
                "\u6807\u51c6\u4e8b\u4ef6\u5c01\u88c5\u4e0a\u62a5",
            ],
            "#EAFBF1",
            "#2E9B6D",
            3,
        ),
        (
            "\u5e73\u53f0\u6cbb\u7406\u5c42",
            [
                "Django API \u7edf\u4e00\u4e8b\u4ef6\u5165\u53e3",
                "\u4e8b\u4ef6\u5f52\u4e00\u5316\u4e0e\u81ea\u52a8\u5206\u7ea7",
                "\u91cd\u590d\u6291\u5236\u4e0e\u6279\u91cf\u5904\u7f6e",
                "\u5b58\u50a8\u7b56\u7565\u6267\u884c\u4e0e\u751f\u547d\u5468\u671f",
                "\u8bc1\u636e\u94fe\u751f\u6210/\u5bfc\u51fa\u9a8c\u7b7e",
                "\u8fb9\u7f18\u76d1\u63a7/\u8d28\u91cf\u76d1\u63a7/\u914d\u7f6e\u4e0b\u53d1/\u5ba1\u8ba1",
            ],
            "#FFF6E8",
            "#D18A2F",
            3,
        ),
        (
            "\u5c55\u793a\u4ea4\u4e92\u5c42",
            [
                "Web \u9875\u9762",
                "GIS \u5730\u56fe",
                "SSE/WebSocket \u5b9e\u65f6\u901a\u9053",
                "AI \u63a5\u53e3\uff08\u81ea\u7136\u8bed\u8a00\u67e5\u8be2\uff09",
            ],
            "#F3EEFF",
            "#7A5AC8",
            2,
        ),
    ]

    def draw_layer(x: float, y: float, w: float, h: float, title: str, items: list[str], fill: str, accent: str, ncols: int) -> None:
        panel = FancyBboxPatch(
            (x, y),
            w,
            h,
            boxstyle="round,pad=0.008,rounding_size=0.012",
            linewidth=1.1,
            edgecolor="#9AA7BD",
            facecolor=fill,
        )
        panel.set_path_effects([pe.SimplePatchShadow(offset=(1.2, -1.2), alpha=0.12), pe.Normal()])
        ax.add_patch(panel)

        badge_w = 0.12
        badge = FancyBboxPatch(
            (x + 0.012, y + h - 0.045),
            badge_w,
            0.032,
            boxstyle="round,pad=0.003,rounding_size=0.008",
            linewidth=0,
            facecolor=accent,
        )
        ax.add_patch(badge)
        ax.text(
            x + 0.012 + badge_w / 2,
            y + h - 0.029,
            title,
            ha="center",
            va="center",
            fontsize=10.5,
            color="white",
            fontweight="bold",
        )

        top_margin = 0.058
        left = x + 0.014
        right = x + w - 0.014
        bottom = y + 0.016
        top = y + h - top_margin

        n = len(items)
        nrows = (n + ncols - 1) // ncols
        grid_w = right - left
        grid_h = top - bottom
        cell_w = grid_w / ncols
        cell_h = grid_h / nrows

        box_w = cell_w * 0.92
        box_h = cell_h * 0.72

        for i, txt in enumerate(items):
            r = i // ncols
            c = i % ncols
            cx = left + c * cell_w + (cell_w - box_w) / 2
            cy = top - (r + 1) * cell_h + (cell_h - box_h) / 2

            node = FancyBboxPatch(
                (cx, cy),
                box_w,
                box_h,
                boxstyle="round,pad=0.004,rounding_size=0.006",
                linewidth=0.85,
                edgecolor="#A8B3C6",
                facecolor="white",
            )
            ax.add_patch(node)
            ax.text(cx + box_w / 2, cy + box_h / 2, txt, ha="center", va="center", fontsize=9.3, color="#1F2B3D")

    for i, (title, items, fill, accent, cols) in enumerate(layers):
        y = y0 + i * (layer_h + gap)
        draw_layer(main_x, y, main_w, layer_h, title, items, fill, accent, cols)

    sec_panel = FancyBboxPatch(
        (sec_x, y0),
        sec_w,
        4 * layer_h + 3 * gap,
        boxstyle="round,pad=0.008,rounding_size=0.012",
        linewidth=1.2,
        edgecolor="#8F99AB",
        facecolor="#F5F7FA",
    )
    sec_panel.set_path_effects([pe.SimplePatchShadow(offset=(1.2, -1.2), alpha=0.10), pe.Normal()])
    ax.add_patch(sec_panel)

    ax.text(
        sec_x + sec_w / 2,
        y0 + 4 * layer_h + 3 * gap - 0.035,
        "\u5b89\u5168\u7cfb\u7edf",
        ha="center",
        va="center",
        fontsize=14,
        color="#202B3C",
        fontweight="bold",
    )

    sec_items = [
        "\u6570\u636e\u5b89\u5168",
        "\u5e94\u7528\u5b89\u5168",
        "\u8bbe\u5907\u63a5\u5165\u5b89\u5168",
        "\u7f51\u7edc\u5b89\u5168",
        "\u4e3b\u673a\u4e0e\u8fdb\u7a0b\u5b89\u5168",
        "\u5b58\u50a8\u5b89\u5168",
        "\u65e5\u5fd7\u5ba1\u8ba1",
        "\u8fd0\u7ef4\u7ba1\u7406\u5b89\u5168",
    ]
    start_y = y0 + 4 * layer_h + 3 * gap - 0.085
    line_h = 0.085
    for i, txt in enumerate(sec_items):
        yy = start_y - i * line_h
        b = FancyBboxPatch(
            (sec_x + 0.03, yy - 0.031),
            sec_w - 0.06,
            0.05,
            boxstyle="round,pad=0.003,rounding_size=0.005",
            linewidth=0.8,
            edgecolor="#A3ACBA",
            facecolor="white",
        )
        ax.add_patch(b)
        ax.text(sec_x + sec_w / 2, yy - 0.006, txt, ha="center", va="center", fontsize=9.5, color="#1F2B3D")

    center_x = main_x + main_w * 0.50
    flow_specs = [
        ("\u524d\u7aef\u91c7\u96c6\u4e0a\u62a5", y0 + layer_h + 0.01, y0 + layer_h + gap - 0.01),
        ("\u5206\u6790\u6a21\u5757\u5904\u7406", y0 + 2 * layer_h + gap + 0.01, y0 + 2 * layer_h + 2 * gap - 0.01),
        ("\u7edf\u4e00\u4e8b\u4ef6\u5165\u5e93\u4e0e\u6cbb\u7406\u7b56\u7565\u6267\u884c", y0 + 3 * layer_h + 2 * gap + 0.01, y0 + 3 * layer_h + 3 * gap - 0.01),
    ]
    for text, y_start, y_end in flow_specs:
        arr = FancyArrowPatch(
            (center_x, y_start),
            (center_x, y_end),
            arrowstyle="-|>",
            mutation_scale=14,
            linewidth=1.5,
            color="#4C5B78",
        )
        ax.add_patch(arr)
        ax.text(center_x + 0.016, (y_start + y_end) / 2, text, ha="left", va="center", fontsize=9.2, color="#3E4B64")

    top_out = FancyArrowPatch(
        (center_x, y0 + 4 * layer_h + 3 * gap - 0.003),
        (center_x, y0 + 4 * layer_h + 3 * gap + 0.03),
        arrowstyle="-|>",
        mutation_scale=14,
        linewidth=1.5,
        color="#4C5B78",
    )
    ax.add_patch(top_out)
    ax.text(
        center_x + 0.016,
        y0 + 4 * layer_h + 3 * gap + 0.015,
        "\u591a\u7aef\u5c55\u793a\u8f93\u51fa",
        ha="left",
        va="center",
        fontsize=9.2,
        color="#3E4B64",
    )

    for i in range(4):
        y = y0 + i * (layer_h + gap) + layer_h / 2
        arr = FancyArrowPatch(
            (main_x + main_w + 0.01, y),
            (sec_x - 0.01, y),
            arrowstyle="-|>",
            mutation_scale=12,
            linewidth=1.1,
            color="#6B7485",
        )
        ax.add_patch(arr)

    ax.text(
        0.04,
        0.03,
        "\u4e3b\u6570\u636e\u6d41\uff1a\u8bbe\u5907\u91c7\u96c6 -> \u5206\u6790\u6267\u884c -> \u4e8b\u4ef6\u6cbb\u7406 -> \u5c55\u793a\u4ea4\u4e92\uff1b\u56db\u5c42\u901a\u8fc7\u7edf\u4e00\u4e8b\u4ef6\u6a21\u578b\u4e0e\u6807\u51c6\u63a5\u53e3\u534f\u540c\u3002",
        ha="left",
        va="center",
        fontsize=9.2,
        color="#5A667D",
    )

    png_path = "docs/figures/system_architecture_thesis.png"
    svg_path = "docs/figures/system_architecture_thesis.svg"
    fig.savefig(png_path, dpi=300, bbox_inches="tight", facecolor="white")
    fig.savefig(svg_path, bbox_inches="tight", facecolor="white")
    print(font_name)
    print(png_path)
    print(svg_path)


if __name__ == "__main__":
    generate()
