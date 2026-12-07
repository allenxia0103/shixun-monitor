from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "docs"
OUT_DIR.mkdir(parents=True, exist_ok=True)

BLACK = "black"
WHITE = "white"
LIGHT = "#f5f5f5"
MID = "#e1e1e1"


def load_font(size: int, bold: bool = False):
    candidates = []
    if bold:
        candidates.extend([r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\simhei.ttf"])
    candidates.extend([r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simsun.ttc", r"C:\Windows\Fonts\simhei.ttf"])
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default()


FT_TITLE = load_font(34, True)
FT_SUB = load_font(24, True)
FT_TEXT = load_font(22, False)
FT_SMALL = load_font(18, False)


def canvas(w=2200, h=1450):
    return Image.new("RGB", (w, h), WHITE)


def rect(draw, box, width=3, fill=None, radius=0):
    if radius > 0:
        draw.rounded_rectangle(box, radius=radius, outline=BLACK, width=width, fill=fill)
    else:
        draw.rectangle(box, outline=BLACK, width=width, fill=fill)


def ellipse(draw, box, width=3, fill=None):
    draw.ellipse(box, outline=BLACK, width=width, fill=fill)


def diamond(draw, box, width=3, fill=None):
    x1, y1, x2, y2 = box
    pts = [((x1 + x2) / 2, y1), (x2, (y1 + y2) / 2), ((x1 + x2) / 2, y2), (x1, (y1 + y2) / 2)]
    draw.polygon(pts, outline=BLACK, fill=fill)
    draw.line(pts + [pts[0]], fill=BLACK, width=width)


def center_text(draw, box, text, font=FT_TEXT, spacing=6):
    x1, y1, x2, y2 = box
    bbox = draw.multiline_textbbox((0, 0), text, font=font, align="center", spacing=spacing)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    tx = x1 + (x2 - x1 - tw) / 2
    ty = y1 + (y2 - y1 - th) / 2
    draw.multiline_text((tx, ty), text, font=font, fill=BLACK, align="center", spacing=spacing)


def label(draw, xy, text, font=FT_SMALL):
    draw.text(xy, text, font=font, fill=BLACK)


def title(draw, text, w):
    box = (620, 30, w - 620, 110)
    rect(draw, box, width=4, fill=WHITE)
    center_text(draw, box, text, FT_TITLE)


def arrow(draw, start, end, width=3, head=14):
    x1, y1 = start
    x2, y2 = end
    draw.line((x1, y1, x2, y2), fill=BLACK, width=width)
    if abs(x2 - x1) >= abs(y2 - y1):
        sign = 1 if x2 > x1 else -1
        pts = [(x2, y2), (x2 - sign * head * 1.6, y2 - head), (x2 - sign * head * 1.6, y2 + head)]
    else:
        sign = 1 if y2 > y1 else -1
        pts = [(x2, y2), (x2 - head, y2 - sign * head * 1.6), (x2 + head, y2 - sign * head * 1.6)]
    draw.polygon(pts, fill=BLACK)


def poly_arrow(draw, pts, width=3, head=14):
    for a, b in zip(pts[:-2], pts[1:-1]):
        draw.line((*a, *b), fill=BLACK, width=width)
    arrow(draw, pts[-2], pts[-1], width=width, head=head)


def poly_line(draw, pts, width=3):
    for a, b in zip(pts[:-1], pts[1:]):
        draw.line((*a, *b), fill=BLACK, width=width)


def save(img, name):
    path = OUT_DIR / name
    img.save(path, dpi=(300, 300))
    print(path)


def business_flow():
    img = canvas()
    draw = ImageDraw.Draw(img)
    w, h = img.size
    title(draw, "系统核心业务流程图", w)

    x_lines = [60, 470, 890, 1310, 1730, 2140]
    lane_names = ["管理人员", "前端设备/无人机", "平台后端", "分析Worker", "展示与存储"]
    top_y, bottom_y = 150, 1370

    rect(draw, (50, top_y, 2150, bottom_y), width=4)
    for x in x_lines[1:-1]:
        draw.line((x, top_y, x, bottom_y), fill=BLACK, width=2)
    for i, name in enumerate(lane_names):
        box = (x_lines[i], 150, x_lines[i + 1], 215)
        rect(draw, box, width=2, fill=MID)
        center_text(draw, box, name, FT_SUB)

    shapes = {
        "m1": ("新增设备/创建任务", (110, 270, 420, 350), "process"),
        "d1": ("采集图像/上报遥测", (540, 270, 820, 350), "process"),
        "p1": ("接收注册、图像与遥测", (960, 270, 1240, 350), "process"),
        "w1": ("调度车辆/环境/人员分析", (1370, 270, 1650, 350), "process"),
        "j1": ("达到告警条件？", (1390, 430, 1630, 560), "decision"),
        "p2": ("写入事件并分级", (960, 620, 1240, 700), "process"),
        "v1": ("告警中心/GIS展示", (1810, 620, 2060, 700), "process"),
        "v2": ("截图录像归档", (1810, 830, 2060, 910), "process"),
        "m2": ("确认告警/处置留痕", (110, 1020, 420, 1100), "process"),
        "end": ("结束", (970, 1180, 1230, 1245), "end"),
    }

    for _, (text, box, kind) in shapes.items():
        if kind == "decision":
            diamond(draw, box, width=3, fill=WHITE)
        elif kind == "end":
            ellipse(draw, box, width=3, fill=LIGHT)
        else:
            rect(draw, box, width=3, fill=LIGHT, radius=12)
        center_text(draw, box, text, FT_TEXT)

    arrow(draw, (420, 310), (540, 310))
    arrow(draw, (820, 310), (960, 310))
    arrow(draw, (1240, 310), (1370, 310))
    arrow(draw, (1510, 350), (1510, 430))

    label(draw, (1540, 585), "是")
    label(draw, (1210, 455), "否，继续监测")
    arrow(draw, (1510, 560), (1100, 620))
    poly_arrow(draw, [(1390, 495), (700, 495), (700, 310), (540, 310)], width=3)

    arrow(draw, (1240, 660), (1810, 660))
    arrow(draw, (1935, 700), (1935, 830))
    poly_arrow(draw, [(1810, 870), (270, 870), (270, 1020)], width=3)
    poly_arrow(draw, [(1935, 910), (1935, 1210), (1230, 1210)], width=3)
    arrow(draw, (420, 1060), (970, 1060))
    arrow(draw, (1100, 1100), (1100, 1180))

    save(img, "system_core_business_flow.png")


def data_flow():
    img = canvas()
    draw = ImageDraw.Draw(img)
    w, h = img.size
    title(draw, "系统数据流图", w)
    rect(draw, (60, 140, 2140, 1360), width=4)

    # external entities
    entities = {
        "cam": ("固定摄像头/\nESP32-CAM", (120, 280, 390, 390)),
        "uav": ("无人机", (120, 520, 390, 630)),
        "user": ("管理人员/\n浏览器", (120, 760, 390, 870)),
        "page": ("首页/告警中心/\nGIS调度页面", (1830, 520, 2090, 650)),
    }
    for text, box in entities.values():
        rect(draw, box, width=3, fill=LIGHT)
        center_text(draw, box, text, FT_TEXT)

    # processes
    procs = {
        "p1": ("边缘采集与接入", (520, 260, 860, 350)),
        "p2": ("网络传输", (960, 260, 1250, 350)),
        "p3": ("AI分析处理", (1360, 260, 1650, 350)),
        "p4": ("统一事件治理", (1360, 500, 1650, 590)),
        "p5": ("查询与可视化服务", (1360, 760, 1700, 850)),
    }
    for text, box in procs.values():
        rect(draw, box, width=3, fill=LIGHT, radius=14)
        center_text(draw, box, text, FT_TEXT)

    stores = {
        "d1": ("设备数据", (610, 1080, 860, 1160)),
        "d2": ("轨迹数据", (940, 1080, 1190, 1160)),
        "d3": ("事件数据", (1270, 1080, 1520, 1160)),
        "d4": ("录像与截图", (1600, 1080, 1880, 1160)),
    }
    for text, box in stores.values():
        rect(draw, box, width=3)
        draw.line((box[0], box[1] + 18, box[2], box[1] + 18), fill=BLACK, width=2)
        center_text(draw, box, text, FT_TEXT)

    arrow(draw, (390, 335), (520, 305))
    label(draw, (420, 275), "图像快照/视频流")
    arrow(draw, (390, 575), (520, 325))
    label(draw, (420, 515), "遥测/轨迹/图像")
    arrow(draw, (390, 815), (1360, 805))
    label(draw, (720, 770), "查询请求/参数配置")

    arrow(draw, (860, 305), (960, 305))
    label(draw, (880, 265), "HTTP / RTSP / MQTT")
    arrow(draw, (1250, 305), (1360, 305))
    label(draw, (1265, 265), "检测输入")
    arrow(draw, (1505, 350), (1505, 500))
    label(draw, (1520, 410), "检测结果")

    arrow(draw, (1700, 805), (1830, 585))
    label(draw, (1710, 710), "统计结果/告警列表/地图数据")

    arrow(draw, (690, 350), (690, 1080))
    label(draw, (705, 760), "设备状态")
    arrow(draw, (1105, 350), (1065, 1080))
    label(draw, (1085, 760), "轨迹数据")
    arrow(draw, (1490, 590), (1400, 1080))
    label(draw, (1435, 840), "结构化事件")
    arrow(draw, (1580, 590), (1730, 1080))
    label(draw, (1645, 840), "截图/录像")

    arrow(draw, (1400, 1080), (1490, 850))
    arrow(draw, (1730, 1080), (1620, 850))

    save(img, "system_data_flow.png")


def conceptual_er():
    img = canvas()
    draw = ImageDraw.Draw(img)
    w, h = img.size
    title(draw, "概念结构 E-R 图", w)
    rect(draw, (50, 140, 2150, 1370), width=4)

    entities = {
        "region": ("区域", (200, 240, 420, 330)),
        "device": ("设备", (820, 240, 1040, 330)),
        "drone": ("无人机设备", (1580, 240, 1840, 330)),
        "user": ("用户", (200, 700, 420, 790)),
        "event": ("告警事件", (900, 700, 1160, 790)),
        "task": ("无人机任务", (1560, 700, 1840, 790)),
        "record": ("录像文件", (420, 1090, 680, 1180)),
        "tele": ("遥测轨迹", (1500, 1090, 1780, 1180)),
    }
    for text, box in entities.values():
        rect(draw, box, width=3, fill=LIGHT)
        center_text(draw, box, text, FT_SUB)

    rels = {
        "r1": ("部署", (520, 240, 660, 330)),
        "r2": ("产生", (930, 460, 1070, 550)),
        "r3": ("执行", (1370, 460, 1510, 550)),
        "r4": ("创建", (520, 700, 660, 790)),
        "r5": ("触发", (1270, 700, 1410, 790)),
        "r6": ("关联", (760, 970, 900, 1060)),
        "r7": ("生成", (1370, 970, 1510, 1060)),
    }
    for text, box in rels.values():
        diamond(draw, box, width=3, fill=WHITE)
        center_text(draw, box, text, FT_TEXT)

    # 区域-部署-设备
    poly_line(draw, [(420, 285), (520, 285)], width=2)
    poly_line(draw, [(660, 285), (820, 285)], width=2)
    label(draw, (455, 250), "1")
    label(draw, (735, 250), "N")

    # 设备-产生-事件
    poly_line(draw, [(930, 330), (930, 460)], width=2)
    poly_line(draw, [(1070, 505), (1030, 505), (1030, 700)], width=2)
    label(draw, (900, 390), "1")
    label(draw, (1040, 620), "N")

    # 无人机设备-执行-任务
    poly_line(draw, [(1710, 330), (1710, 460)], width=2)
    poly_line(draw, [(1370, 505), (1310, 505), (1310, 745), (1560, 745)], width=2)
    label(draw, (1730, 390), "1")
    label(draw, (1490, 705), "N")

    # 用户-创建-任务
    poly_line(draw, [(420, 745), (520, 745)], width=2)
    poly_line(draw, [(660, 745), (1560, 745)], width=2)
    label(draw, (455, 705), "1")
    label(draw, (1460, 705), "N")

    # 任务-触发-事件
    poly_line(draw, [(1560, 745), (1410, 745)], width=2)
    poly_line(draw, [(1270, 745), (1160, 745)], width=2)
    label(draw, (1480, 705), "1")
    label(draw, (1180, 705), "N")

    # 事件-关联-录像
    poly_line(draw, [(980, 790), (980, 970)], width=2)
    poly_line(draw, [(760, 1015), (720, 1015), (720, 1135), (680, 1135)], width=2)
    label(draw, (995, 880), "1")
    label(draw, (690, 1095), "N")

    # 任务-生成-轨迹
    poly_line(draw, [(1700, 790), (1700, 970)], width=2)
    poly_line(draw, [(1370, 1015), (1330, 1015), (1330, 1135), (1500, 1135)], width=2)
    label(draw, (1720, 880), "1")
    label(draw, (1430, 1095), "N")

    save(img, "conceptual_er_diagram.png")


def deployment_topology():
    img = canvas(2300, 1450)
    draw = ImageDraw.Draw(img)
    w, h = img.size
    title(draw, "系统部署拓扑图", w)
    rect(draw, (60, 140, 2240, 1370), width=4)

    # front-end acquisition
    acq = (100, 230, 520, 760)
    rect(draw, acq, width=4)
    center_text(draw, (100, 230, 520, 295), "前端采集端", FT_SUB)
    cam = (160, 340, 460, 415)
    esp = (160, 475, 460, 550)
    uav = (160, 610, 460, 685)
    for box, text in [(cam, "固定摄像头"), (esp, "ESP32-CAM"), (uav, "无人机终端")]:
        rect(draw, box, width=3, fill=LIGHT)
        center_text(draw, box, text, FT_TEXT)

    # user access
    user_zone = (100, 930, 520, 1120)
    rect(draw, user_zone, width=4)
    center_text(draw, (100, 930, 520, 995), "用户访问端", FT_SUB)
    browser = (160, 1005, 460, 1080)
    rect(draw, browser, width=3, fill=LIGHT)
    center_text(draw, browser, "浏览器访问端", FT_TEXT)

    # network ingress
    network = (670, 350, 1080, 760)
    rect(draw, network, width=4)
    center_text(draw, (670, 350, 1080, 415), "网络接入层", FT_SUB)
    video_ingress = (750, 465, 1000, 550)
    msg_ingress = (750, 600, 1000, 685)
    rect(draw, video_ingress, width=3, fill=LIGHT)
    rect(draw, msg_ingress, width=3, fill=LIGHT)
    center_text(draw, video_ingress, "视频流接入\nHTTP / RTSP", FT_TEXT)
    center_text(draw, msg_ingress, "消息接入\nMQTT / 4G / 5G", FT_TEXT)

    # platform services
    server = (1240, 230, 1930, 980)
    rect(draw, server, width=4)
    center_text(draw, (1240, 230, 1930, 295), "平台服务端", FT_SUB)
    service_boxes = [
        ("Django Web / REST API", (1320, 340, 1850, 405)),
        ("MQTT Broker / 桥接服务", (1320, 450, 1850, 515)),
        ("交通 / 环境 / 人员 Worker", (1320, 560, 1850, 625)),
        ("YOLO / OCR 推理服务", (1320, 670, 1850, 735)),
        ("GIS 数据服务", (1320, 780, 1850, 845)),
    ]
    for box_text, box in service_boxes:
        rect(draw, box, width=3, fill=LIGHT)
        center_text(draw, box, box_text, FT_TEXT)

    # storage
    storage = (1240, 1085, 1930, 1270)
    rect(draw, storage, width=4)
    center_text(draw, (1240, 1085, 1930, 1145), "数据与存储层", FT_SUB)
    db = (1360, 1175, 1580, 1245)
    files = (1640, 1175, 1890, 1245)
    rect(draw, db, width=3, fill=LIGHT)
    rect(draw, files, width=3, fill=LIGHT)
    center_text(draw, db, "数据库", FT_TEXT)
    center_text(draw, files, "录像与截图文件", FT_TEXT)

    # note
    note = (1990, 430, 2200, 770)
    rect(draw, note, width=3, fill=LIGHT)
    center_text(draw, note, "部署说明\n\n固定摄像头与 ESP32-CAM\n通过 HTTP / RTSP\n提供图像流与快照；\n无人机通过 MQTT / 4G / 5G\n回传遥测、轨迹与事件；\n浏览器通过 HTTP / WebSocket\n访问平台页面与接口。", FT_TEXT)

    # major topology arrows only
    arrow(draw, (520, 495), (670, 495))
    label(draw, (545, 455), "图像流 / 快照")
    arrow(draw, (520, 645), (670, 645))
    label(draw, (545, 610), "遥测 / 轨迹 / 事件")

    arrow(draw, (1080, 495), (1240, 495))
    label(draw, (1110, 455), "设备接入链路")
    arrow(draw, (460, 1042), (1240, 372))
    label(draw, (720, 990), "HTTP / WebSocket")

    arrow(draw, (1585, 980), (1585, 1085))
    label(draw, (1605, 1015), "业务数据 / 文件归档")

    save(img, "system_deployment_topology.png")


def device_access_flow():
    img = canvas()
    draw = ImageDraw.Draw(img)
    w, h = img.size
    title(draw, "设备接入模块核心流程图", w)
    rect(draw, (60, 140, 2140, 1420), width=4)

    shapes = {
        "start": ("开始", (920, 190, 1280, 260), "ellipse"),
        "s1": ("管理员录入设备信息", (840, 320, 1360, 400), "process"),
        "s2": ("平台创建设备记录\n并分配 device_id", (840, 450, 1360, 550), "process"),
        "s3": ("设备发起注册/心跳上报", (840, 580, 1360, 660), "process"),
        "d1": ("鉴权是否通过？", (900, 710, 1300, 850), "decision"),
        "fail": ("拒绝接入并返回错误", (220, 730, 680, 810), "process"),
        "s4": ("更新 last_seen、status\n写入设备状态", (840, 900, 1360, 1000), "process"),
        "d2": ("抓拍/视频接口可访问？", (900, 1050, 1300, 1190), "decision"),
        "fault": ("标记故障/离线\n记录异常日志", (220, 1060, 680, 1160), "process"),
        "s5": ("提供 /capture 与 /stream\n供 Worker 和前端调用", (1480, 1060, 1960, 1160), "process"),
        "s7": ("周期心跳保活", (1500, 860, 1940, 940), "process"),
        "d3": ("心跳超时？", (1510, 650, 1930, 790), "decision"),
        "online": ("保持在线状态", (1520, 480, 1920, 560), "process"),
        "offline": ("标记 offline\n并触发状态告警", (1520, 280, 1920, 380), "process"),
        "end": ("结束/等待下一轮上报", (820, 1310, 1380, 1370), "ellipse"),
    }

    for _, (text, box, kind) in shapes.items():
        if kind == "ellipse":
            ellipse(draw, box, width=3, fill=LIGHT)
        elif kind == "decision":
            diamond(draw, box, width=3, fill=WHITE)
        else:
            rect(draw, box, width=3, fill=LIGHT, radius=14)
        center_text(draw, box, text, FT_TEXT)

    # main vertical path
    arrow(draw, (1100, 260), (1100, 320))
    arrow(draw, (1100, 400), (1100, 450))
    arrow(draw, (1100, 550), (1100, 580))
    arrow(draw, (1100, 660), (1100, 710))
    arrow(draw, (1100, 850), (1100, 900))
    arrow(draw, (1100, 1000), (1100, 1050))

    # auth branch
    label(draw, (1115, 865), "是")
    label(draw, (760, 780), "否")
    arrow(draw, (900, 780), (680, 780))
    poly_arrow(draw, [(680, 780), (680, 1340), (820, 1340)], width=3)

    # interface availability
    label(draw, (1320, 1120), "是")
    label(draw, (760, 1120), "否")
    arrow(draw, (1300, 1120), (1480, 1120))
    arrow(draw, (900, 1120), (680, 1120))
    poly_arrow(draw, [(680, 1120), (680, 1340), (820, 1340)], width=3)

    # success branch
    arrow(draw, (1720, 1060), (1720, 940))
    arrow(draw, (1720, 860), (1720, 790))
    label(draw, (1440, 720), "否")
    label(draw, (1945, 720), "是")

    # no timeout -> keep online -> loop back heartbeat
    poly_arrow(draw, [(1510, 720), (1440, 720), (1440, 520), (1520, 520)], width=3)
    poly_arrow(draw, [(1920, 520), (1980, 520), (1980, 900), (1940, 900)], width=3)

    # timeout -> offline -> end
    poly_arrow(draw, [(1930, 720), (2010, 720), (2010, 330), (1920, 330)], width=3)
    poly_arrow(draw, [(1520, 330), (1430, 330), (1430, 1340), (1380, 1340)], width=3)

    # normal completion
    poly_arrow(draw, [(1720, 1160), (1720, 1340), (1380, 1340)], width=3)

    save(img, "device_access_core_flow.png")


if __name__ == "__main__":
    business_flow()
    data_flow()
    conceptual_er()
    deployment_topology()
    device_access_flow()
