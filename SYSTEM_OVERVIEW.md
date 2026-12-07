# 视频监控管理系统功能说明（毕业设计用）

> 本文档用于论文中的“系统功能与技术实现”章节，内容已按当前代码实现状态更新（含 AI 辅助模块、边缘节点、无人机协同、质量监测与证据导出能力）。

## 1. 系统概述
本系统面向多源视频安防场景，提供“设备接入 → 智能分析 → 事件治理 → 存储归档 → 可视化调度 → AI 问答”的闭环能力。  
系统以 Django 为统一平台，联动交通、环境、人员三类异步 Worker，并扩展无人机遥测链路、边缘节点健康管理与 OpenAI 兼容 AI 接口。

当前实现包含两条主业务链路：
- 监控业务链路：摄像头/无人机数据进入平台，生成标准化事件并在 Web 端展示与处置。
- 自然语言交互链路：AI 代理聚合事件、设备、存储、边缘节点上下文，通过 `/api/ai/*` 与 `/v1/chat/completions` 提供问答服务。

## 2. 软硬件与技术环境
- 操作系统：Windows 11（开发运行环境）
- 后端框架：Django + Django Channels（HTTP + WebSocket）
- 数据库：SQLite（当前项目默认），模型可迁移至其他关系型数据库
- 智能分析：Ultralytics YOLO（交通/环境/人员检测）
- 检测增强：SAHI 切片检测（交通、环境可配置启用）
- OCR：PaddleOCR / EasyOCR / CnOCR（车牌识别多引擎）
- 图像处理：OpenCV、Pillow、NumPy
- 前端：Django 模板 + JS/CSS 自定义页面
- 地图服务：高德地图（AMAP_KEY/AMAP_WEB_KEY）
- AI 模块：OpenAI 兼容调用 + 本地 Ollama（如 `qwen2.5:1.5b`）
- 采集侧：ESP32-CAM（`/stream` 与 `/capture`）

## 3. 系统总体架构

### 3.1 设备接入层
- 摄像头设备：通过 `Device` 管理设备 ID、流地址、地理位置、状态与心跳。
- 无人机设备：通过 `DroneDevice` 与 `DroneTelemetry` 管理飞行状态、轨迹、控制参数与联动告警。
- 边缘节点：通过 `EdgeNode` 与 `EdgeNodeAlert` 维护边缘节点注册、心跳、在线状态与状态告警。

### 3.2 分析执行层
- `traffic_worker.py`：车牌识别、车流统计、超速检测、违停检测。
- `environment_worker.py`：火灾/烟雾识别，温度事件联动（含传感器预留与接口）。
- `personnel_worker.py`：人员入侵、聚集、摔倒、出入统计、人脸与 ReID/Gait 融合特征提取。
- overlay 服务：输出叠加画面与实时状态，平台侧提供 capture/stream/state 代理接口。

### 3.3 平台治理层（Django API）
- 统一事件入口：`/api/event/`、`/api/events/batch/`、`/api/heartbeat/`。
- 事件治理：自动分级、事件类型归一化、规则引擎（抑制/升级）、误报标注、批量处置。
- 运行监控：模块运行态快照、质量告警、边缘节点告警、设备在线检测。
- 存储治理：录像归档、生命周期清理、备份副本策略、缺失文件修复。
- 证据导出：`/api/events/export/` 与签名校验 `verify-signature`。

### 3.4 展示与交互层
- Web 页面：总览、设备、告警、交通、环境、人员、存储、GIS、无人机、用户与系统配置。
- 实时通信：无人机遥测支持 WebSocket（`/ws/drone/<drone_id>/`）与 SSE。
- AI 问答：`/api/ai/context`、`/api/ai/action`、`/api/ai/chat`、`/v1/chat/completions`。

## 4. 功能模块与实现方式

### 4.1 设备与组织管理
- 设备增删改查：`/api/devices/`、`/api/devices/<id>/`。
- 区域与警种管理：`/api/regions/`、`/api/police-types/`。
- 心跳驱动状态：根据 `HEARTBEAT_TIMEOUT_SECONDS` 判定在线/离线。
- 可选固定设备预置：支持固定设备编号快速初始化测试环境。

### 4.2 事件接入与治理
- 单事件接入：`POST /api/event/`，支持 `snapshot_base64`、`extra`、`clip_url`。
- 批量处置：`/api/events/batch/` 支持确认、误报、删除。
- 事件闭环：`/api/events/<id>/resolve/` 支持确认与误报标注。
- 事件类型覆盖：`plate/speed/flow/parking/fire/smoke/temperature/face/entry/exit/fall/crowd/intrusion/other`。

### 4.3 交通分析模块
- 车牌检测与 OCR 识别，支持置信度门限、校正、投票机制与冷却机制。
- 车流统计：基于虚拟线与轨迹统计流量。
- 超速检测：双线测速 + 距离参数换算速度。
- 违停检测：区域驻留时长 + 位移阈值判定。

### 4.4 环境分析模块
- 火灾/烟雾识别：YOLO + SAHI 可选增强。
- 阈值动态更新：支持 `env-config` 与 `worker-config` 在线调参。
- 温度联动：`/api/temperature/ingest/` 与 `/api/temperature/latest/`。

### 4.5 人员分析模块
- 人员检测、入侵识别、聚集识别、摔倒识别、出入统计。
- 人脸能力：有模型时进行识别，无模型时可退化为检测逻辑。
- ReID/Gait 特征：写入 `PersonTrackFeature`，用于跨时间检索。
- 相似检索接口：`/api/personnel/reid/search/`。

### 4.6 实时画面与状态接口
- 叠加抓拍/流代理：
  - 交通：`/api/traffic/overlay/capture`、`/api/traffic/overlay/stream`
  - 环境：`/api/environment/overlay/capture`、`/api/environment/overlay/stream`
  - 人员：`/api/personnel/overlay/capture`、`/api/personnel/overlay/stream`
- 实时状态：`/api/traffic/live`、`/api/environment/live`、`/api/personnel/live`。
- 失败回退：overlay 不可用时自动回退到 capture 拉取并输出兜底状态。

### 4.7 智能存储与证据链
- 录像记录：`Recording` 关联源事件、等级、保留天数、过期时间。
- 录像策略：`urgent_only / key_levels / all / none` 可配置。
- 自动清理：过期清理、缺失文件清理、备份副本修复。
- 证据链：事件、截图、录像 SHA256 计算并写入 `extra.evidence_chain`。
- 导出验签：`/api/events/export/` 返回签名头，`/api/events/export/verify-signature/` 校验完整性。

### 4.8 GIS 调度模块
- 事件空间分布：`/api/gis/event-distribution/`。
- 位置检索：`location-search / location-center / location-index / search-diagnose`。
- 地理数据：支持高德在线检索与本地行政区索引双路径。

### 4.9 边缘节点模块
- 注册与心跳：`/api/edge/register/`、`/api/edge/heartbeat/`。
- 节点查询：`/api/edge/nodes/`。
- 告警查询：`/api/edge/alerts/`（offline/stale/fault/recovered）。
- 状态计算：基于心跳超时与宽限时间自动判定并触发状态转移告警。

### 4.10 无人机协同模块
- 无人机设备管理：`/api/drone/devices/`、`/api/drone/devices/<id>/`。
- 遥测接入：`/api/drone/telemetry/ingest/`。
- 实时与历史：`/api/drone/telemetry/live/`、`/api/drone/telemetry/latest/`。
- 告警联动：`/api/drone/alerts/linked/` 计算无人机周边事件。
- 控制能力：航线、禁飞区、返航命令、命令回执。
- 演示能力：模拟轨迹与场景注入（demo scenario）。
- 双通道推送：SSE + WebSocket (`/ws/drone/<drone_id>/`)。

### 4.11 AI 辅助模块（WorkBuddy/微信/Ollama 可接入）
- 上下文接口：`GET /api/ai/context/`，聚合设备、事件、存储、边缘节点快照。
- 动作接口：`POST /api/ai/action/`，支持：
  - `get_device_status`
  - `get_recent_events`
  - `get_storage_stats`
  - `get_edge_status`
- 聊天接口：`POST /api/ai/chat/`（业务化问答）。
- OpenAI 兼容接口：`POST /v1/chat/completions`（支持 `messages` 与 `stream`）。
- 模型代理：后端通过 `AI_PROXY_OPENAI_BASE_URL` 与 `AI_PROXY_OPENAI_MODEL` 对接本地 Ollama 或云模型。
- 直答兜底：针对“最近告警/紧急告警/存储状态”等问题提供规则直答，减少上游依赖。

### 4.12 运行态监控与反馈调参
- 模块运行态：`/api/module-runtime/` 输出 traffic/environment/personnel 运行快照。
- 质量运行态：`/api/quality/runtime/` 与 `/api/quality/runtime/export/`。
- 反馈统计：`/api/feedback/stats/`。
- 调参应用：`/api/worker-config/apply-feedback/` 支持 dry-run 与实际落库。
- Worker 配置中心：`/api/worker-config/` 按 scope 在线下发参数。

### 4.13 安全与权限管理
- 鉴权方式：`X-Api-Token` 或 `Authorization: Bearer <token>`。
- 统一安全控制：支持必选鉴权、签名校验、防重放、限流。
- 安全健康检查：`/api/ingest/security-health/` 与历史审计。
- 用户管理：登录、注册、个人信息、管理员启停用户。

## 5. 关键算法与策略

### 5.1 目标检测与切片增强
- 基于 YOLO 进行通用检测。
- 在小目标场景下可启用 SAHI 切片，降低漏检风险。

### 5.2 车牌 OCR 与后处理
- 检测框裁剪后多 OCR 引擎识别。
- 通过置信度重标定、字符纠错、窗口投票与冷却去重提升稳定性。

### 5.3 行为识别与时序异常
- `core.behavior`：基于帧间差分推断运动状态与行为标签。
- `core.video_anomaly`：融合预测误差、光流/块运动与上下文偏离，输出时序异常分数。

### 5.4 画面质量评估
- `core.video_quality` 计算亮度、对比度、清晰度、噪声、偏色、冻结趋势。
- 将质量问题写入事件 `extra`，并可触发质量告警事件。

### 5.5 自动分级与类型归一化
- 事件等级按类型映射基础等级，并结合置信度上调/下调。
- 对输入 `event_type/object_label/behavior_label` 进行归一化，减少异构来源差异。

### 5.6 规则引擎（抑制与升级）
- 在时间窗内对重复事件进行抑制，减少告警风暴。
- 达到阈值后自动升级等级，提升高风险事件优先级。

### 5.7 平台运行态告警
- 模块状态（online/stale/offline）变化可自动发出平台事件。
- 质量问题、边缘节点状态变化可自动生成治理事件用于统一看板展示。

## 6. 数据库设计要点
主要实体如下：
- `Region`：区域字典。
- `PoliceType`：警种字典。
- `Device`：摄像头设备信息与地理位置。
- `Event`：统一事件中心（类型、等级、置信度、截图、扩展字段）。
- `PersonTrackFeature`：人员 ReID/Gait/Face 融合特征与身份轨迹。
- `Recording`：录像归档、保留策略与过期管理。
- `EnvConfig`：环境阈值配置。
- `WorkerConfig`：各模块运行参数配置中心。
- `IngestSecurityCheckLog`：安全健康审计日志。
- `EdgeNode`：边缘节点注册与运行状态。
- `EdgeNodeAlert`：边缘节点状态转移告警。
- `TemperatureReading`：温度采集记录。
- `DroneDevice`：无人机设备信息。
- `DroneTelemetry`：无人机轨迹与状态数据。
- `UserProfile`：用户扩展信息。

## 7. 核心接口分组（实现态）
- 设备/组织：`/api/devices`、`/api/regions`、`/api/police-types`
- 事件治理：`/api/event`、`/api/events`、`/api/events/batch`、`/api/events/export`
- 交通/环境/人员：`/api/traffic/*`、`/api/environment/*`、`/api/personnel/*`
- 存储：`/api/recordings`、`/api/recordings/stats`、`/api/storage/cleanup`
- GIS：`/api/gis/*`
- 无人机：`/api/drone/*`
- 边缘节点：`/api/edge/*`
- AI 代理：`/api/ai/*`、`/v1/chat/completions`
- 运行与质量：`/api/module-runtime`、`/api/quality/runtime`
- 安全审计：`/api/ingest/security-health`

## 8. 数据流与业务流程

### 8.1 监控主链路
1. 设备端提供抓拍/视频流（`/capture`、`/stream`）。
2. Worker 周期抓帧并执行检测/OCR/行为分析。
3. 结果通过 `/api/event/` 上报（可带截图、扩展字段）。
4. 平台执行事件归一化、分级、规则治理、证据链补全。
5. 录像与截图进入存储策略与清理策略闭环。
6. Web 与 API 页面实时展示并支持处置反馈。

### 8.2 AI 问答链路
1. 客户端（Web/WorkBuddy/微信等）向 `/v1/chat/completions` 或 `/api/ai/chat/` 发送消息。
2. 平台构建上下文快照（设备、事件、存储、边缘节点）。
3. 根据问题可先执行动作函数，再调用 Ollama/OpenAI 兼容模型。
4. 返回自然语言结果（支持 stream）。

### 8.3 无人机链路
1. 无人机遥测通过 `/api/drone/telemetry/ingest/` 入库。
2. 平台更新无人机状态并可自动生成联动告警。
3. 前端通过 SSE 或 WebSocket 获取实时遥测。
4. 可下发返航与控制配置，并通过命令回执闭环确认执行状态。

## 9. 已实现的可靠性与安全机制
- 接口级鉴权：统一 token/session 控制。
- 可选 HMAC 签名：防篡改 + 防重放（nonce） + 时间窗校验。
- 接口限流：支持通道级限频。
- 设备/节点健康：心跳超时判定、stale/offline 过渡状态。
- 事件稳态治理：重复抑制、等级升级、告警冷却。
- 媒体容错：overlay 失败回退、缓存短期兜底、媒体缺失清理与修复。
- 证据完整性：导出文件与证据链哈希签名校验。

## 10. 当前实现边界与后续扩展方向
- 已实现：
  - 交通、环境、人员三类分析链路及可视化闭环。
  - 边缘节点、无人机、AI 问答、质量监测、证据导出签名。
  - 运行参数在线下发与反馈驱动调参。
- 可持续扩展：
  - 更高阶行为模型替换启发式算法。
  - 温湿度/气体等多传感器融合告警。
  - GPU 推理与多机分布式部署。
  - 更多 AI 工具调用与知识库增强问答。

---

