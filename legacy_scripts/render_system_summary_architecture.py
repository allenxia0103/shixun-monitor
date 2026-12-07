from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "system_summary_architecture.png"

W, H = 2200, 1500
BG = "white"
BLACK = "black"
GREY = "#d9d9d9"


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
FONT_BAR = load_font(24, bold=True)
FONT_BOX = load_font(22)
FONT_SIDE = load_font(22, bold=True)


def center_text(draw: ImageDraw.ImageDraw, box, text: str, font, fill=BLACK, spacing=6):
    x1, y1, x2, y2 = box
    bbox = draw.multiline_textbbox((0, 0), text, font=font, align="center", spacing=spacing)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    tx = x1 + (x2 - x1 - tw) / 2
    ty = y1 + (y2 - y1 - th) / 2
    draw.multiline_text((tx, ty), text, font=font, fill=fill, align="center", spacing=spacing)


def rect(draw: ImageDraw.ImageDraw, box, width=3, fill=None):
    draw.rectangle(box, outline=BLACK, width=width, fill=fill)


def arrow(draw: ImageDraw.ImageDraw, start, end, width=3, head=10):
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

# Left layer tags
tags = [
    ("业务层", (20, 80, 80, 250)),
    ("服务层", (20, 305, 80, 640)),
    ("平台层", (20, 700, 80, 1100)),
    ("基础资源层", (20, 1160, 80, 1420)),
]
for text, box in tags:
    rect(draw, box, width=2, fill=GREY)
    center_text(draw, box, "\n".join(list(text)), FONT_SIDE)

# Main and security frames
main = (100, 20, 1670, 1450)
safe = (1730, 20, 2160, 1450)
rect(draw, main, width=4)
rect(draw, safe, width=4)

center_text(draw, (1730, 35, 2160, 95), "安全系统", FONT_TITLE)

# Layer separators in main frame
service_top = 270
platform_top = 675
resource_top = 1130
for y in (service_top, platform_top, resource_top):
    draw.line((100, y, 1670, y), fill=BLACK, width=3)

# Business layer
b_boxes = [
    ("首页与统计看板", (180, 105, 500, 185)),
    ("告警中心", (620, 105, 940, 185)),
    ("设备管理", (1060, 105, 1380, 185)),
    ("GIS调度", (1400, 105, 1590, 185)),
]
for text, box in b_boxes:
    rect(draw, box, width=3)
    center_text(draw, box, text, FONT_BOX)

# Service layer
s_bar = (170, 305, 1600, 365)
rect(draw, s_bar, width=3)
center_text(draw, s_bar, "统一业务服务", FONT_BAR)

s_boxes = [
    ("设备接入服务", (160, 420, 480, 510)),
    ("无人机巡检服务", (560, 420, 900, 510)),
    ("交通分析服务", (980, 420, 1290, 510)),
    ("环境分析服务", (1360, 420, 1620, 510)),
    ("人员分析服务", (220, 545, 520, 635)),
    ("智能存储服务", (700, 545, 1000, 635)),
    ("用户与权限服务", (1180, 545, 1540, 635)),
]
for text, box in s_boxes:
    rect(draw, box, width=3)
    center_text(draw, box, text, FONT_BOX)

# Platform layer
p_bar = (170, 715, 1600, 775)
rect(draw, p_bar, width=3)
center_text(draw, p_bar, "统一平台支撑", FONT_BAR)

p_boxes = [
    ("Django后端", (140, 835, 420, 915)),
    ("RESTful接口", (480, 835, 760, 915)),
    ("MQTT桥接", (820, 835, 1060, 915)),
    ("异步Worker调度", (1120, 835, 1520, 915)),
    ("统一事件模型", (220, 980, 520, 1060)),
    ("告警分级与治理", (620, 980, 980, 1060)),
    ("GIS数据服务", (1080, 980, 1360, 1060)),
    ("运行参数配置", (1420, 980, 1620, 1060)),
]
for text, box in p_boxes:
    rect(draw, box, width=3)
    center_text(draw, box, text, FONT_BOX)

# Resources layer
r_bar = (250, 1180, 1520, 1240)
rect(draw, r_bar, width=3)
center_text(draw, r_bar, "基础资源与运行环境", FONT_BAR)

r_boxes = [
    ("计算资源", (160, 1300, 420, 1380)),
    ("存储资源", (520, 1300, 780, 1380)),
    ("网络资源", (880, 1300, 1140, 1380)),
    ("数据库资源", (1240, 1300, 1500, 1380)),
    ("边缘采集资源", (1060, 1180, 1580, 1240)),  # visual overlap avoided? move? no
]
# Redefine edge box separately to avoid overlap
edge_box = ("边缘采集资源", (1530, 1300, 1635, 1380))
for text, box in r_boxes[:-1]:
    rect(draw, box, width=3)
    center_text(draw, box, text, FONT_BOX)
rect(draw, (1540, 1300, 1640, 1380), width=3)
center_text(draw, (1540, 1300, 1640, 1380), "边缘\n采集", FONT_BOX)

# Security boxes
sec_boxes = [
    ("数据安全", (1810, 140, 2080, 215)),
    ("应用安全", (1810, 250, 2080, 325)),
    ("设备接入安全", (1810, 360, 2080, 435)),
    ("网络安全", (1810, 470, 2080, 545)),
    ("主机与进程安全", (1810, 580, 2080, 655)),
    ("存储安全", (1810, 690, 2080, 765)),
    ("日志审计", (1810, 800, 2080, 875)),
    ("运维管理安全", (1810, 910, 2080, 985)),
]
for text, box in sec_boxes:
    rect(draw, box, width=3)
    center_text(draw, box, text, FONT_BOX)

# Light arrows to security
arrow(draw, (1670, 820), (1785, 820), width=5, head=14)
arrow(draw, (1670, 1220), (1785, 1220), width=5, head=14)

center_text(draw, (1730, 1040, 2160, 1125), "对业务、平台、数据与运维\n提供横向安全保障", FONT_BOX)

OUT.parent.mkdir(parents=True, exist_ok=True)
img.save(OUT, dpi=(300, 300))
print(OUT)
