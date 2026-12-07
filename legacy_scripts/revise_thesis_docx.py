from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.enum.text import WD_PARAGRAPH_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn


ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / "docs" / "thesis_original.docx"
OUTPUT = ROOT / "docs" / "thesis_revised_blind_review.docx"


REFERENCE_ITEMS = [
    "[1] 游昊, 吕文涛, 叶丹, 等. 基于深度学习的车辆检测方法研究进展[J]. 无线电工程, 2025, 55(02): 230-245.",
    "[2] 于泳波, 袁栋梁, 孙振, 等. 基于YOLOv8s的城市背景烟火检测算法[J]. 无线电工程, 2024, 54(11): 2566-2575.",
    "[3] 荣幸, 张志华, 冯东东, 等. 融合上下文信息和注意力机制的行人检测算法[J]. 无线电工程, 2024, 54(09): 2152-2161.",
    "[4] 倪云峰, 霍洁, 侯颖, 等. 基于YOLOv8-OCR的井下人员检测算法[J]. 无线电工程, 2024, 54(08): 1847-1853.",
    "[5] 张淑卿, 王亚超, 肖寒. 基于改进YOLOv5的雾霾天气下行人车辆检测算法[J]. 无线电工程, 2024, 54(02): 249-257.",
    "[6] 雷帮军, 余翱, 余快. 基于YOLOv8s改进的小目标检测算法[J]. 无线电工程, 2024, 54(04): 857-870.",
    "[7] XU R, RAZAVI S N, ZHENG R. Edge video analytics: a survey on applications, systems and enabling techniques[J]. IEEE Communications Surveys & Tutorials, 2023, 25(4): 2951-2982.",
    "[8] BADIDI E, MOUMANE K, EL GHAZI F. Opportunities, applications, and challenges of edge-AI enabled video analytics in smart cities: a systematic review[J]. IEEE Access, 2023, 11: 80543-80572.",
    "[9] WANG C Y, BOCHKOVSKIY A, LIAO H Y M. YOLOv7: trainable bag-of-freebies sets new state-of-the-art for real-time object detectors[C]//Proceedings of the IEEE/CVF Conference on Computer Vision and Pattern Recognition. Piscataway, NJ: IEEE, 2023: 7464-7475.",
    "[10] ZHAO Y, LV W, XU S, et al. DETRs beat YOLOs on real-time object detection[C]//Proceedings of the IEEE/CVF Conference on Computer Vision and Pattern Recognition. Piscataway, NJ: IEEE, 2024: 16965-16974.",
    "[11] ZHANG Y, SUN P, JIANG Y, et al. ByteTrack: multi-object tracking by associating every detection box[C]//Computer Vision - ECCV 2022. Cham: Springer, 2022: 1-21.",
    "[12] DUONG H T, LE V T, HOANG V T. Deep learning-based anomaly detection in video surveillance: a survey[J]. Sensors, 2023, 23(11): 5024.",
    "[13] ALAM E, SUFIAN A, DUTTA P, et al. Vision-based human fall detection systems using deep learning: a review[J]. Computers in Biology and Medicine, 2022, 146: 105626.",
    "[14] 李双远, 李其昌. 基于Django大学生网络空间安全攻防实践教学平台的设计与研究[J]. 吉林化工学院学报, 2022, 39(07): 67-71.",
    "[15] 魏庆禹, 周琦祥, 张龙琴, 等. 基于Web的水箱液位控制系统仿真平台开发[J]. 吉林化工学院学报, 2023, 40(03): 33-37.",
    "[16] 孙国祥, 蔡嘉奇, 周新竹, 等. 基于阵列式ESP32-CAM的番茄根系表型原位测量方法[J]. 农业工程学报, 2023, 39(18): 172-182.",
    "[17] 陈垦, 王世法, 谭屈山, 等. 高速公路无线施工视频监控、图像处理及编码技术综述[J]. 无线电工程, 2023, 53(08): 1815-1828.",
    "[18] 王正家, 王思宇, 景嘉宝. 基于双目视觉的车前行人检测方法研究[J]. 无线电工程, 2024, 54(01): 14-23.",
    "[19] ULTRALYTICS. Ultralytics YOLO[EB/OL]. [2026-03-13]. https://github.com/ultralytics/ultralytics.",
    "[20] 娄策力, 仝明磊, 薛亮. 基于子词编码的自然场景文字识别[J]. 无线电工程, 2023, 53(08): 1800-1806.",
    "[21] 王志成. 基于WebGIS的建设用地监测信息系统的设计与实现: 以邵东县为例[J]. 测绘地理信息, 2021, 46(04): 109-111.",
    "[22] 袁武彬, 邓越, 胡辉. 基于GIS的教育资源承载力分析与空间可视化[J]. 地理空间信息, 2024, 22(05): 38-40.",
    "[23] 周阳宗, 陶少雄, 吴仕红. 数字孪生引江补汉工程建设与应用实践[J]. 中国水利, 2025(23): 58-65.",
    "[24] 黄娟. 数字孪生淠史杭灌区建设实践与成效分析[J]. 中国水利, 2025(13): 42-49.",
    "[25] 王思如, 杨松, 刘欣, 等. 雄安新区智慧水务管理系统顶层设计研究[J]. 中国水利, 2025(13): 66-72.",
    "[26] 于海泓. 数字孪生黄河“全链条”建设思考与实践[J]. 中国水利, 2025(13): 14-23.",
    "[27] 刘子玄, 李海波, 刘政, 等. 基于MySQL主从复制和Keepalived的B-TrunC宽带集群T-HSS网元HA设计与实现[J]. 现代信息科技, 2025, 9(22): 103-108.",
    "[28] 邓力, 周进, 刘全义. 改进型YOLOv8算法在火灾探测中的应用[J]. 安全与环境学报, 2025, 25(03): 888-897.",
    "[29] 全国信息技术标准化技术委员会(SAC/TC 28). 系统与软件工程 系统与软件质量要求和评价(SQuaRE) 第51部分: 就绪可用软件产品(RUSP)的质量要求和测试细则: GB/T 25000.51-2016[S]. 北京: 中国标准出版社, 2016.",
    "[30] 任睿晗, 杨超, 杨凯, 等. 面向整车系统的自动驾驶安全测试研究综述[J]. 软件学报, 2026, 37(01): 157-179.",
    "[31] 程换新, 乔庆元, 骆晓玲, 等. 基于改进YOLOv8的无人机航拍图像目标检测算法[J]. 无线电工程, 2024, 54(04): 871-881.",
    "[32] 付振江, 罗俊松, 宁进, 等. 无人机集群通信的应用现状及展望[J]. 无线电工程, 2023, 53(01): 3-10.",
    "[33] 陆建荣, 石怀峰. 基于车载异构网络的数据聚合终端设计[J]. 无线电工程, 2022, 52(04): 664-670.",
    "[34] 李有春, 汤春俊, 梁加凯, 等. 无人机输电线路巡检照片号牌文字识别方法[J]. 无线电工程, 2024, 54(06): 1560-1568.",
    "[35] 侯建刚, 马子茹, 刘东海, 等. 基于无人机航拍的河道施工水污染图像智能识别与定位[J]. 水利水电技术(中英文), 2025, 56(S1): 67-75.",
    "[36] 张勇, 黄沁. 面向网联无人机的低空安全防控策略研究[J]. 无线电工程, 2025, 55(10): 2114-2122.",
]


REPLACEMENTS: dict[int, str] = {
    5: "随着数字中国、平安中国和智慧城市建设持续推进，视频监控平台正由单纯录像留存系统转向集设备接入、智能分析、告警处置和证据管理于一体的综合业务平台。针对传统平台设备异构、事件口径不统一、告警与媒体文件关联薄弱以及后期运维调参成本高等问题，本文设计并实现了一套基于 Web 的视频监控管理系统。",
    6: "系统以 Django 为后端框架，以普通摄像头和 ESP32-CAM 为前端采集终端，结合 YOLO、OCR、OpenCV 和 GIS 技术，完成了设备接入、交通/环境/人员三类 Worker 分析、统一事件建模、告警自动分级、截图与录像归档、GIS 展示以及运行参数在线治理。本文所称“轻量化”主要指面向普通 CPU 与低成本设备的部署级轻量化，包括快照优先采集、小模型配置选型、按需图像增强和参数热更新；并不将模型剪枝、量化或蒸馏作为已完成成果。",
    7: "在 16 路设备接入规模下，系统功能测试通过率达到 100%，核心 API 探测成功率达到 100%，总体响应时延 P50 为 9.09 ms、P95 为 17.57 ms；72 h 连续运行期间未出现服务宕机、明显内存泄漏或主录像文件丢失。后端通过 `Event.id`、`Recording.source_event` 以及 `extra.evidence_chain` 中的 SHA256 摘要建立事件、截图和录像的证据链关联。研究结果表明，该系统能够满足中小规模园区、校园和基层治理场景下的视频监控、异常发现、告警联动和证据留存需求。对于无人机协同巡检，本文将其明确界定为后续扩展方向，而不再作为已实现模块和已完成测试内容表述。",
    17: "With the continued advancement of digital governance and smart-city construction, video surveillance platforms are evolving from pure video repositories into integrated systems for device access, intelligent analytics, alert handling, and evidence management. To address heterogeneous device access, inconsistent event semantics, weak alert-to-media linkage, and high tuning cost in conventional platforms, this thesis designs and implements a Web-based video surveillance management system.",
    19: "The system uses Django as the backend framework and integrates commodity cameras, ESP32-CAM nodes, YOLO detection, OCR recognition, OpenCV-based preprocessing, and GIS visualization. It implements unified device access, three asynchronous workers for traffic, environment, and personnel analytics, a unified event model, automatic alert grading, screenshot and recording archiving, GIS presentation, and online runtime parameter governance. In this thesis, “lightweight” refers to deployment-oriented optimization for CPU and low-cost devices rather than model pruning, quantization, or distillation.",
    21: "Under a 16-device deployment scale, the functional test pass rate reaches 100%, the success rate of core API probing reaches 100%, and the overall response latency is 9.09 ms at P50 and 17.57 ms at P95. During 72 hours of continuous operation, no service crash, obvious memory leak, or primary recording loss is observed. The backend links events, snapshots, and recordings through `Event.id`, `Recording.source_event`, and SHA256-based evidence-chain digests. These results indicate that the system can satisfy practical surveillance, anomaly detection, alert linkage, and evidence retention requirements in small- and medium-scale scenarios. UAV collaboration is treated only as a future extension rather than a completed subsystem.",
    150: "边缘采集技术的关键不只是“采到图像”，还包括图像传输方式与设备负载之间的平衡。结合 `esp32_cam/main.py` 的实际实现，本系统前端节点主要提供 `/capture` 与 `/stream` 两个 HTTP 接口：前者用于 Worker 周期抓图，后者用于浏览器实时预览。与持续全量上传相比，“快照优先、视频流补充”的策略能够降低 ESP32-CAM 的带宽占用和发热压力，更符合当前毕业设计代码的真实实现边界。",
    151: "ESP32-CAM 侧仅承担图像采集与 HTTP 发布，不在端侧执行复杂推理或帧差阈值触发逻辑。",
    152: "因此，本文将边缘轻量化的重点界定为采集链路简化和负载控制，而非端侧模型压缩或端侧行为识别。ESP32-CAM 与平台侧 Worker 的分工更加符合当前系统实现，也更适合本科毕业设计阶段的工程范围。",
    156: "在平台侧，为辅助行为分析和时序异常判断，可使用轻量帧差方法估计相邻帧变化，其基本形式为：",
    157: "D_t = (1/N) Σ|I_t(i) - I_(t-1)(i)|",
    158: "其中，I_t(i) 表示第 t 帧第 i 个像素的灰度值，N 为参与计算的像素总数，D_t 为平均灰度差。当前工程实现将图像缩放为 32×24 灰度签名后再计算差异，用于 `core.behavior` 与 `core.video_anomaly` 中的轻量时序分析，而不是作为 ESP32-CAM 端侧触发逻辑。",
    161: "在监控场景中，目标尺度小、背景复杂和视角变化大是常见问题。雷帮军等针对小目标检测提出改进方法，提高了模型对复杂背景下细粒度目标的感知能力[7]。需要说明的是，本文并未对 YOLO 网络结构本身进行剪枝、量化或蒸馏改造，轻量化主要依赖 `cpu_fast` 等模型配置选型、快照优先采集和按需图像增强。因此，本文更强调部署级工程平衡，而不把算法结构改进作为核心贡献。",
    163: "IoU(B_pred, B_gt) = Area(B_pred ∩ B_gt) / Area(B_pred ∪ B_gt)",
    164: "其中，B_pred 表示预测框，B_gt 表示真实框，IoU 越大表示预测框与真实目标的重合程度越高。该指标在车辆、环境和人员三类模块的检测与跟踪中均被用作统一的空间匹配度量。",
    167: "在识别模型选择上，本系统支持 `ensemble`、`easyocr`、`cnocr` 和 `paddle` 四种后端，并通过 `_pick_ocr_candidate()` 对候选结果做再校准。工程上不直接采用 OCR 原始输出，而是将 OCR 置信度、车牌检测置信度、车辆关联得分和图像质量分数融合为综合评分：",
    168: "S_ocr = ω1·s_ocr + ω2·s_det + ω3·s_assoc + ω4·q, 且 ω1 + ω2 + ω3 + ω4 = 1",
    169: "其中，s_ocr 为 OCR 原始置信度，s_det 为车牌检测置信度，s_assoc 为车牌与车辆框的关联评分，q 为图像质量分数，依据亮度、清晰度与增强效果归一化到 [0,1]；权重可通过系统配置项在线调整。",
    175: "d = R × arccos(sinφ1·sinφ2 + cosφ1·cosφ2·cos(λ1 - λ2))",
    176: "其中，R 为地球半径，φ1、φ2 为两点纬度，λ1、λ2 为两点经度。该公式可用于设备邻近关系判断和 GIS 页面中的空间展示计算；若后续接入无人机轨迹，也可复用同一空间距离计算方法。",
    247: "在关键数据表中，`Device`、`Event`、`Recording` 和 `WorkerConfig` 是最核心的四类业务表。",
    248: "Device 表用于记录前端采集设备，主要字段包括：`id`、`name`、`device_id`、`region_id`、`police_type_id`、`status`、`ip_address`、`stream_url`、`latitude`、`longitude`、`last_seen`、`created_at` 和 `updated_at`。其中 `device_id` 为平台侧唯一设备编号，与前端 Worker 上报数据直接对应。",
    249: "Event 表是统一告警中心的核心表，主要字段包括：`id`、`device_id`、`event_type`、`level`、`confidence`、`object_label`、`object_confidence`、`behavior_label`、`behavior_confidence`、`snapshot_url`、`snapshot_file`、`occurred_at`、`acknowledged`、`is_false_alarm`、`handled_at` 和 `extra`。`extra` 用于保存 OCR 结果、图像质量分数、证据链摘要等扩展信息。",
    250: "Recording 表用于保存录像与片段归档，主要字段包括：`id`、`device_id`、`source_event_id`、`level`、`start_time`、`end_time`、`file_path`、`is_key`、`retention_days`、`expire_at` 和 `created_at`；`WorkerConfig` 表则通过 `scope + payload` 的方式保存交通、环境、人员和平台级运行参数。",
    255: "为保证平台接口清晰、易扩展且便于多终端协同，本系统以 RESTful 接口为主、以轻量消息桥接为扩展预留。当前已完成并稳定投入使用的是基于 HTTP/JSON 的接口体系；MQTT 等消息机制仅作为无人机和异构边缘节点的后续扩展方案，而不作为正文中的已完成主链路。",
    259: "系统部署采用“边缘采集端+平台服务端+浏览器访问端”的轻量化方案。本文实际验证环境为 Windows 11 单机部署：平台侧运行 Django、SQLite3、Web 页面和交通/环境/人员三类 Worker；前端侧由普通摄像头、ESP32-CAM 与浏览器访问端组成。代码结构对 Linux 和 MySQL/PostgreSQL 具备迁移条件，但本文未将其作为已完成部署结果宣称。",
    260: "硬件方面，中心主机采用普通 PC 的 CPU 环境即可完成演示和中小规模验证；若后续提升并发规模，可再引入独立 GPU、独立数据库或对象存储。这样的表述将部署结论限定在论文已验证范围内，避免把规划中的生产级架构写成既有事实。",
    272: "车辆分析模块由 `traffic_worker.py` 与 `traffic_analytics_worker.py` 协同完成。系统在 `models/model_profiles.json` 中预置 `cpu_fast`、`cpu_accurate` 和 `cnn_advanced` 三档模型配置，通过小模型选型、快照优先抓取和图像增强开关实现部署级轻量化。需要说明的是，本文未对 YOLO 网络结构做剪枝、量化或蒸馏，因此“轻量化”指工程部署策略，而非检测算法创新。",
    274: "在识别阶段，系统支持 `ensemble`、`easyocr`、`cnocr` 和 `paddle` 四种 OCR 后端。对检测出的车牌 ROI，程序先进行颜色优化、放大、去噪、CLAHE 增强与锐化，再由 `_pick_ocr_candidate()` 结合 OCR 置信度、检测置信度、车辆关联得分和图像质量分数做再校准，最后输出稳定文本结果。",
    282: "环境分析模块由 `environment_worker.py` 实现，采用“快照拉取+YOLO 检测+阈值过滤+事件上报”的处理链路。系统默认每 2 s 从前端设备 `/capture` 接口获取图像，经过 gamma、CLAHE、去噪和锐化等增强后送入 `fire_smoke.pt` 模型。在检测层，模块支持 SAHI 切片推理开关，用于提高复杂背景和较小火烟目标的检出稳定性。",
    284: "烟雾检测与火焰检测共用同一推理链路，但在事件映射和阈值策略上独立处理。程序通过独立的 `FIRE_CONF` 与 `SMOKE_CONF` 门限控制两类结果，并允许管理员在线更新参数。与火焰相比，烟雾目标边界模糊、对比度低且更易受云雾、蒸汽和逆光背景影响，因此论文只将当前结果表述为工程可用性验证，而不夸大为算法层面的普适最优。",
    286: "在告警处理阶段，环境模块将 `fire` 与 `smoke` 结果统一转换为标准化事件写入平台。Worker 在检测到目标后，先检查 `(device_id, event_type)` 对应的最近上报时间；若仍处于 `COOLDOWN_SECONDS` 冷却窗口，则不重复上报，否则再附带截图、图像质量分数和模型信息调用 `/api/event/`。该设计配合 `/api/worker-config/` 的热更新机制，使火烟阈值与冷却时间可以不停机调整。",
    291: "摔倒检测支持“启发式模式”和“姿态增强模式”两种实现。启发式模式以人体框纵横比为主判据，定义：",
    292: "r_t = w_t / h_t",
    293: "其中，w_t 和 h_t 分别表示第 t 帧人体框宽度和高度。当 `A_t >= 2500` 且 `r_t >= θ_fall` 连续满足 `N_fall` 帧时，触发摔倒候选；当前系统默认 `θ_fall = 1.2`、`N_fall = 3`。为给出参数依据，本文使用 `media/test_videos/fall.mp4`、`entry_exit.mp4` 与 `face.mp4` 做小样本离线标定：按每 5 帧采样并使用 `yolov8n` 检测人体时，阈值 1.0 在正样本中出现 12 帧命中、在 `entry_exit.mp4` 中也出现 8 帧命中，误触发风险较高；阈值 1.2 时正样本仍保留 6 帧命中且最大连续命中达到 3 帧，而两组负样本均为 0 帧命中；阈值 1.4 时正样本最大连续命中降为 2 帧，容易漏检。因此本文选择 `θ_fall = 1.2` 与 `N_fall = 3` 作为当前工程参数。若启用姿态模式，则进一步利用关键点包围盒纵横比替代普通检测框，提高对斜躺和弯腰场景的区分能力。",
    297: "按 2026 年 3 月 2 日系统运行快照统计，人员模块累计事件约 1000 条，其中 `intrusion` 平均置信度约 0.897，`entry` 约 0.859，`exit` 约 0.825，`fall` 约 0.444，模块综合平均置信度约 0.748。`fall` 事件明显低于其他类型，原因主要有三点：一是当前事件置信度直接继承人框检测置信度，未单独训练摔倒分类器；二是真实摔倒样本较少，参数设置更偏保守；三是俯视角、遮挡和弯腰动作会导致框体纵横比波动。因此，本文将摔倒检测定位为轻量工程告警，而不是高精度医学级跌倒识别，并通过连续帧、最小面积与 pose 模式开关降低误报。",
    299: "为解决交通、环境和人员模块事件口径不一致的问题，平台以 `/api/event/` 作为统一入口，并建立 `Event` 模型。该模型的核心字段包括：`device`、`event_type`、`level`、`confidence`、`object_label`、`object_confidence`、`behavior_label`、`behavior_confidence`、`snapshot_file`、`occurred_at` 和 `extra`。其中 `Event.id` 作为全局唯一事件标识，`Recording.source_event` 外键、`snapshot_file/snapshot_url` 以及 `extra.evidence_chain` 共同构成“事件—截图—录像”关联主链。",
    302: "系统的智能存储模块围绕“事件驱动截取、分级保留、证据哈希、定期巡检”四个环节实现。录像抽取由 `core/clipper.py` 调用 ffmpeg 完成，事件落库后按 `Event.id` 建立 `Recording.source_event` 关联，截图由 `snapshot_file` 保存，录像级别和保留期限写入 `retention_days` 与 `expire_at`。",
    303: "在证据链实现上，后端通过 `_build_event_evidence_chain()` 计算事件字段、截图文件及关联录像的 SHA256 摘要，并将 `event_sha256`、`snapshot_sha256`、`recording_sha256` 和 `chain_sha256` 写入 `Event.extra.evidence_chain`。历史数据可通过 `backfill_event_evidence_chain` 管理命令补全，从而避免“有事件无关联标识”的问题。",
    304: "在存储治理上，系统根据等级设置 180/90/30 天三档保留期限；对需要副本的关键录像，可通过 `ensure_recording_copies()` 自动补齐备份；`cleanup_expired_recordings()`、`cleanup_missing_recordings()` 与 `cleanup_missing_snapshots()` 定期清理过期或失效记录，保证数据库与文件系统一致。",
    305: "前端 `/api/recordings/` 接口支持按设备、等级、是否关键录像和时间范围检索，返回结果包含归档目录、保留期限、过期时间和访问路径。由此形成从事件编号到截图、再到录像文件和哈希摘要的可追溯链路。",
    323: "在运行参数管理方面，系统设计了 `WorkerConfig` 配置模型，并通过 `/api/worker-config/` 以 `traffic`、`environment`、`personnel`、`platform` 四类作用域管理参数。管理员在系统配置页提交参数后，后端先进行类型转换、上下限约束与 `payload` 合并，再以“单作用域单记录”的方式保存；各 Worker 默认每 10 s 拉取一次最新配置，将阈值、处理周期、冷却时间、OCR 重标定权重和融合权重更新到本地内存。若出现非法值，Worker 会按安全边界回退并记录变更日志，从而降低多 Worker 参数漂移和误配置风险。",
    329: "本系统测试以 2026 年 3 月 2 日运行快照为主，补充参考修订阶段的本地指标核对结果。论文正式结论所依据的主环境为 Windows 11、Python 3.11、Django 5.2、SQLite3 和交通、环境、人员三类 Worker 并行部署；前端由固定摄像头、ESP32-CAM 与浏览器组成。本文同时对接口安全、截图缺失清理、录像副本修复和证据链回填等工程场景进行脚本与自动化用例验证，但尚未完成 Linux 真实部署与弱网场景长稳测试，因此相关结论只限于当前实验环境。",
    330: "测试方案分为功能测试、接口测试、性能测试、异常场景与参数热更新验证、多设备协同稳定性测试以及存储治理与数据一致性验证六类，重点覆盖设备接入、告警展示、Worker 配置热更新、截图缺失清理、录像副本修复、事件哈希回填和录像回放等场景。",
    332: "功能测试依据第 3.2 节需求设计，覆盖设备接入、车辆分析、环境分析、人员分析、告警管理、智能存储、GIS 调度、系统配置与用户权限管理等核心模块。考虑到无人机协同部分尚未形成稳定闭环，本次功能测试未将其纳入已完成模块统计。测试方法采用“页面操作 + 接口调用 + 数据核验”相结合的方式，重点验证系统主要业务链路是否完整可用，以及各模块之间的数据联动是否正常。",
    338: "性能测试主要统计核心接口成功率和延迟，并结合运行日志观察进程阻塞与页面刷新情况。需要说明的是，受毕业设计环境限制，本文尚未给出 32/64 路并发、系统吞吐量、Linux 服务器资源占用和弱网恢复等大规模指标，因此本节结论只反映 16 路 CPU 部署条件下的性能表现。",
    341: "多设备协同稳定性测试主要面向系统 7×24 持续值守场景展开。测试时同时接入 16 路设备，由 Django 后端与交通、环境、人员三类 Worker 并发运行，持续执行图像抓取、AI 分析、事件上报、告警展示和录像归档等任务。结合 72 h 回归快照结果，系统连续运行期间未出现服务宕机、接口不可用或数据库中断；在该时间窗内，系统共产生 417 条事件，录像主文件缺失数为 0，核心接口探测 P50 为 6.84 ms、P95 为 46.85 ms。",
    344: "存储治理与数据一致性验证主要围绕录像文件的生成、归档、检索和回放过程展开。根据 72 h 回归快照，平台共归档录像 69 条，其中关键录像 64 条，占比 92.75%，主文件缺失率为 0。事件记录可通过 `source_event`、截图路径和证据链摘要定位对应媒体文件，未发现“有录像无事件”或“有事件无主文件”的明显异常。",
    345: "需要说明的是，本文对存储治理的验证重点在于一致性与修复机制，并未进一步开展极限磁盘写入、对象存储迁移或海量长期归档测试。因此，所谓“闭环可用”应理解为当前实验环境下的工程结果，而非生产级存储性能上限。",
    348: "同时，测试也暴露出一些需要继续完善的问题：一是当前验证规模仍以中小规模部署为主，尚未覆盖更高并发和弱网边界；二是论文尚未补充公开数据集上的 mAP、F1、精确率和召回率等算法指标；三是摔倒与烟雾场景的样本量仍偏小，结论更偏向工程可用性；四是 Linux 服务器与更大规模数据库部署仍需补测。上述边界在修订稿中已明确写入，避免将未完成验证的内容表述为既有事实。",
    355: "工程优化点与完成情况",
    356: "已完成的工程优化点",
    357: "结合系统实现，本文可总结的并非算法原创突破，而是三项工程层面的优化结果。第一，围绕多场景监控构建了“设备接入 + 多 Worker 分析 + 统一 Event 模型”的平台化实现，使不同模块结果能够在同一告警中心检索和处置。第二，通过 `WorkerConfig`、参数上下限校验和 Worker 周期拉取机制，实现了阈值、冷却时间和融合权重的在线治理，降低了运行期调参成本。第三，通过 `Recording.source_event`、截图字段和 SHA256 证据链，把事件、截图和录像串联为可回查的媒体链路。上述内容属于工程整合与治理优化，不将其表述为算法层面的原创突破。",
    358: "无人机协同巡检扩展方向",
    364: "存在的不足",
    365: "尽管系统已实现主线核心功能，但仍存在明显不足。第一，当前轻量化主要停留在部署与配置层面，尚未完成模型剪枝、量化、蒸馏等算法级研究。第二，论文验证环境仍以 Windows 11 + SQLite3 为主，尚未形成 Linux 服务器、弱网与更大规模设备接入下的长期测试结果。第三，摔倒与烟雾识别仍缺少公开数据集上的 mAP、F1 等对比实验，现阶段更多体现为工程可用性而非算法最优性。第四，无人机协同巡检虽已预留数据模型与接口，但尚未完成实飞联调和稳定闭环。",
    367: "后续研究可从四个方向展开：一是围绕 YOLO/OCR 链路开展量化、蒸馏或剪枝等真正的算法级轻量化研究；二是迁移至 Linux + MySQL/PostgreSQL 环境并补充 32/64 路、弱网、中断恢复和资源占用测试；三是引入公开数据集与真实场景样本，对火烟、摔倒等任务补充精确率、召回率、F1 和 mAP 指标；四是继续推进无人机协同巡检，实现实飞链路、任务闭环和 GIS 联动验证。",
    370: "本论文的完成离不开许多老师、同学和家人的帮助。首先，衷心感谢指导教师徐杰老师在课题选题、系统实现、论文撰写和整体修改过程中给予的耐心指导与严格要求，使我能够逐步完成从工程实现到论文表达的全过程。其次，感谢实验室同学在系统联调、测试验证和问题排查过程中提供的帮助，使本课题能够顺利推进。最后，感谢家人在毕业设计期间给予的理解与支持。谨向所有帮助过我的老师、同学和亲友致以诚挚谢意。",
    420: "附录A 小样本摔倒阈值标定记录。为给出 `FALL_ASPECT_THRESHOLD = 1.2` 与 `FALL_FRAMES = 3` 的工程依据，本文使用 `media/test_videos/fall.mp4`、`entry_exit.mp4` 和 `face.mp4` 三段本地测试视频进行离线标定。标定脚本调用 `models/yolov8n.pt` 检测人体目标，每 5 帧采样一次，并按 `A_t >= 2500` 的面积门限统计候选帧。",
    421: "当纵横比阈值取 1.0 时，正样本 `fall.mp4` 命中 12 帧、最大连续命中 6 帧，但负样本 `entry_exit.mp4` 也命中 8 帧、最大连续命中 4 帧，误触发风险较高。",
    422: "当阈值提高到 1.2 时，正样本仍保留 6 帧命中且最大连续命中为 3 帧，而 `entry_exit.mp4` 与 `face.mp4` 两组负样本均为 0 帧命中，因此能够兼顾召回与误报控制。",
    423: "当阈值进一步提高到 1.4 时，正样本最大连续命中仅为 2 帧，无法满足当前 `FALL_FRAMES = 3` 的触发条件，容易漏检。因此，本文将 `θ_fall = 1.2` 与 `N_fall = 3` 作为当前演示环境的默认参数，并在正文中明确该结论仅来源于小样本工程标定。",
    424: "附录B 证据链与存储治理实现清单。平台通过 `Event.id`、`Recording.source_event`、`snapshot_file`/`snapshot_url` 以及 `extra.evidence_chain` 关联事件、截图和录像。`backfill_event_evidence_chain` 用于历史事件 SHA256 回填，`cleanup_storage` 用于过期录像清理、缺失媒体清理和副本修复。",
    425: "证据链中包含 `event_sha256`、`snapshot_sha256`、`recording_sha256` 和 `chain_sha256` 四类摘要字段，可用于导出校验与回查核对。这一设计解决了原稿中“事件—媒体文件关联描述不清”的问题，也为后续答辩中的实现说明提供了直接依据。",
    426: "附录C 修订阶段补充核对说明。修订过程中又执行了 `python manage.py evaluate_system --samples 20` 对接口成功率、时延和存储字段做一致性检查，用于辅助核对正文描述；该命令结果不替代正文中的 2026 年 3 月 2 日基准快照。",
    427: "上述附录内容旨在给出参数选择和证据链实现的直接工程依据，避免正文只给结论不给出处。",
}


BLANK_INDICES = [371, 372, 373, 374, 375, 376, 378, 429, 430]
FORMULA_INDICES = [151, 157, 163, 168, 175, 292]


def set_update_fields_on_open(doc: Document) -> None:
    settings = doc.settings.element
    node = settings.find(qn("w:updateFields"))
    if node is None:
        node = OxmlElement("w:updateFields")
        settings.append(node)
    node.set(qn("w:val"), "true")


def replace_paragraph_text(doc: Document, index: int, text: str) -> None:
    p = doc.paragraphs[index]
    for run in p.runs:
        run.text = ""
    if p.runs:
        p.runs[0].text = text
    else:
        p.add_run(text)


def set_paragraph_alignment(doc: Document, index: int, alignment: WD_PARAGRAPH_ALIGNMENT) -> None:
    doc.paragraphs[index].alignment = alignment


def main() -> None:
    if not INPUT.exists():
        raise FileNotFoundError(INPUT)

    doc = Document(INPUT)

    for index, text in REPLACEMENTS.items():
        replace_paragraph_text(doc, index, text)

    for index in BLANK_INDICES:
        replace_paragraph_text(doc, index, "")

    for index, item in enumerate(REFERENCE_ITEMS, start=381):
        replace_paragraph_text(doc, index, item)

    for index in FORMULA_INDICES:
        set_paragraph_alignment(doc, index, WD_PARAGRAPH_ALIGNMENT.CENTER)

    set_update_fields_on_open(doc)
    doc.save(OUTPUT)
    print(OUTPUT)


if __name__ == "__main__":
    main()
