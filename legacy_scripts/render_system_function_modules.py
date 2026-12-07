from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "system_function_module_overview.png"

W, H = 2200, 1400
BG = "white"
BLACK = "black"


def load_font(size: int, bold: bool = False):
    candidates = []
    if bold:
        candidates.extend(
            [
                r"C:\Windows\Fonts\msyhbd.ttc",
                r"C:\Windows\Fonts\simhei.ttf",
            ]
        )
    candidates.extend(
        [
            r"C:\Windows\Fonts\msyh.ttc",
            r"C:\Windows\Fonts\simsun.ttc",
            r"C:\Windows\Fonts\simhei.ttf",
        ]
    )
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default()


FONT_TITLE = load_font(34, bold=True)
FONT_BOX = load_font(24, bold=False)
FONT_SMALL = load_font(20, bold=False)


def rect(draw: ImageDraw.ImageDraw, box, width=3, fill=None):
    draw.rectangle(box, outline=BLACK, width=width, fill=fill)


def center_text(draw: ImageDraw.ImageDraw, box, text: str, font, spacing=6):
    x1, y1, x2, y2 = box
    bbox = draw.multiline_textbbox((0, 0), text, font=font, align="center", spacing=spacing)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    tx = x1 + (x2 - x1 - tw) / 2
    ty = y1 + (y2 - y1 - th) / 2
    draw.multiline_text((tx, ty), text, font=font, fill=BLACK, align="center", spacing=spacing)


def arrow(draw: ImageDraw.ImageDraw, start, end, width=3, head=14):
    x1, y1 = start
    x2, y2 = end
    draw.line((x1, y1, x2, y2), fill=BLACK, width=width)
    if x1 == x2:
        sign = 1 if y2 > y1 else -1
        draw.polygon(
            [(x2, y2), (x2 - head, y2 - sign * head * 1.6), (x2 + head, y2 - sign * head * 1.6)],
            fill=BLACK,
        )
    elif y1 == y2:
        sign = 1 if x2 > x1 else -1
        draw.polygon(
            [(x2, y2), (x2 - sign * head * 1.6, y2 - head), (x2 - sign * head * 1.6, y2 + head)],
            fill=BLACK,
        )


img = Image.new("RGB", (W, H), BG)
draw = ImageDraw.Draw(img)

outer = (80, 60, 2120, 1320)
rect(draw, outer, width=4)

title_box = (760, 90, 1440, 180)
rect(draw, title_box, width=4)
center_text(draw, title_box, "视频监控管理系统", FONT_TITLE)

# First-row modules
row1 = [
    ("设备接入与管理模块", (130, 290, 490, 410)),
    ("无人机巡检与\n任务管理模块", (530, 290, 910, 410)),
    ("车辆分析模块", (950, 290, 1270, 410)),
    ("环境分析模块", (1310, 290, 1630, 410)),
    ("人员分析模块", (1670, 290, 1990, 410)),
]

for text, box in row1:
    rect(draw, box, width=3)
    center_text(draw, box, text, FONT_BOX)

alert_box = (790, 560, 1410, 700)
rect(draw, alert_box, width=4)
center_text(draw, alert_box, "告警管理模块", FONT_TITLE)

row3 = [
    ("智能存储模块", (340, 900, 760, 1020)),
    ("GIS调度模块", (890, 900, 1310, 1020)),
    ("用户与权限管理模块", (1440, 900, 1860, 1020)),
]
for text, box in row3:
    rect(draw, box, width=3)
    center_text(draw, box, text, FONT_BOX)

# side annotations
center_text(draw, (140, 1090, 1960, 1135), "数据采集与接入  →  智能分析与事件生成  →  告警治理  →  存储、调度与权限控制", FONT_SMALL)

# main arrows and buses
# title to row1 area
arrow(draw, (1100, 180), (1100, 245), width=4, head=18)

# analysis bus below first-row modules
mid_bus_y = 470
draw.line((310, mid_bus_y, 1810, mid_bus_y), fill=BLACK, width=3)
for _, box in row1:
    x1, y1, x2, y2 = box
    cx = (x1 + x2) // 2
    arrow(draw, (cx, y2), (cx, mid_bus_y), width=3, head=12)

# bus to alert module
arrow(draw, (1100, mid_bus_y), (1100, 560), width=4, head=18)

# alert to lower distribution bus
lower_bus_y = 830
draw.line((550, lower_bus_y, 1650, lower_bus_y), fill=BLACK, width=3)
arrow(draw, (1100, 700), (1100, lower_bus_y), width=4, head=18)

for _, box in row3:
    x1, y1, x2, y2 = box
    cx = (x1 + x2) // 2
    arrow(draw, (cx, lower_bus_y), (cx, y1), width=3, head=12)

# brief note
note_box = (118, 1160, 2080, 1260)
rect(draw, note_box, width=2)
center_text(
    draw,
    note_box,
    "说明：设备接入与无人机模块负责前端感知，车辆、环境、人员模块负责智能分析，\n告警管理模块负责统一事件汇聚与分级处置，智能存储、GIS调度和用户权限模块负责治理与展示。",
    FONT_SMALL,
)

OUT.parent.mkdir(parents=True, exist_ok=True)
img.save(OUT, dpi=(300, 300))
print(OUT)
