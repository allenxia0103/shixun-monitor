# 基于参考文献的系统补强（已落地）

本文档对应以下三篇文献中的可落地点，并说明在当前系统中的实现位置。

- `基于预测网络的视频异常行为检测方法_庄旭.pdf`
- `视频侦查技术应用平台与专业教学的融合与创新_张雅丽.pdf`
- `智能视频监控系统综合实验设计_丁建伟.pdf`

## 1) 预测网络思想的工程化落地（轻量版）

来源：庄旭（预测误差 + 长期运动上下文 + 运动一致性约束）

实现：

- 新增模块 [core/video_anomaly.py](/c:/Users/33426/Desktop/毕业设计/camera2/core/video_anomaly.py)
- 在事件接收入口 [api/views.py](/c:/Users/33426/Desktop/毕业设计/camera2/api/views.py) `event_report` 自动计算并回写：
  - `extra.temporal_anomaly.anomaly_score`
  - `extra.temporal_anomaly.prediction_error`
  - `extra.temporal_anomaly.flow_inconsistency`
  - `extra.temporal_anomaly.context_deviation`
  - `extra.temporal_anomaly_score`
  - 缺省情况下自动补 `extra.fused_score`

说明：当前是 CPU 友好的“近似实现”，用于在线推理和工程闭环，不依赖重型训练流程。

## 2) 视频质量巡检与故障线索

来源：张雅丽（清晰度/亮度/噪声/冻结等质量问题轮巡与告警）

实现：

- 新增模块 [core/video_quality.py](/c:/Users/33426/Desktop/毕业设计/camera2/core/video_quality.py)
- 在 [api/views.py](/c:/Users/33426/Desktop/毕业设计/camera2/api/views.py) `event_report` 中对快照自动评估并回写：
  - `extra.vision_quality`（缺省补全）
  - `extra.vision_brightness / vision_contrast / vision_sharpness`
  - `extra.vision_noise / vision_color_cast / vision_freeze_streak`
  - `extra.quality_issues / quality_issue_count / quality_metrics`

可识别问题：

- `brightness_low` / `brightness_high`
- `contrast_low`
- `blur`
- `noise_high`
- `color_cast`
- `frame_freeze`

并已升级为可独立告警流：

- 触发后自动生成 `event_type=other` 的质量告警事件（冷却去重）
- 告警字段：`extra.quality_alert / quality_issue / quality_source_event_id`
- 运行接口：`GET /api/quality/runtime/`
- 导出接口：`GET /api/quality/runtime/export/`
- 管理端页面：`系统配置` 已集成质量告警参数与质量运行态看板
- 设备总览页（`/devices/`）已集成质量指标卡与问题分布

## 3) 规则型异常行为补强（线+区域）

来源：丁建伟（“越线驻留 + 区域驻留”规则型行为分析）

实现：

- 扩展人员 worker [tools/personnel_worker.py](/c:/Users/33426/Desktop/毕业设计/camera2/tools/personnel_worker.py)
- 在原有“越线进出 + 摔倒”基础上，新增“多边形区域驻留入侵”规则，触发 `intrusion` 事件。

新增参数：

- `PERSONNEL_INTRUSION_ENABLED`
- `PERSONNEL_INTRUSION_POLYGON`
- `PERSONNEL_INTRUSION_DWELL_FRAMES`
- `PERSONNEL_INTRUSION_COOLDOWN_SECONDS`
- `PERSONNEL_INTRUSION_MIN_AREA`

并同步到人员配置默认项（`/api/worker-config/?scope=personnel`）。

## 4) 关键配置（settings）

新增运行参数位于 [monitoring/settings.py](/c:/Users/33426/Desktop/毕业设计/camera2/monitoring/settings.py)：

- 时序异常融合：
  - `TEMPORAL_CONTEXT_WINDOW`
  - `TEMPORAL_WARMUP_FRAMES`
  - `TEMPORAL_WEIGHT_PRED`
  - `TEMPORAL_WEIGHT_FLOW`
  - `TEMPORAL_WEIGHT_CONTEXT`
- 质量巡检阈值：
  - `VISION_BRIGHTNESS_LOW / HIGH`
  - `VISION_CONTRAST_LOW`
  - `VISION_SHARPNESS_LOW`
  - `VISION_NOISE_HIGH`
  - `VISION_COLOR_CAST_HIGH`
  - `VISION_FREEZE_SIMILARITY`
  - `VISION_FREEZE_STREAK`

平台可配置项（`scope=platform`）：

- `quality_alert_enabled`
- `quality_alert_min_issues`
- `quality_alert_cooldown_seconds`

## 5) 验证

新增 API 测试覆盖：

- 事件上报后自动写入时序异常与质量字段
- 已有 `fused_score` 的兼容性（不会被覆盖）

## 6) Quality Runtime Trend (2026-03)

- `GET /api/quality/runtime/` now returns `trend_granularity` and `trend_points`.
- `/dashboard/` and `/devices/` now render a mini quality trend chart from runtime payload.
- Export endpoint remains `GET /api/quality/runtime/export/` for table/backfill analysis.

## 7) Temporal Backend Upgrade (2026-03)

- Added switchable temporal flow backend in `core/video_anomaly.py`: `lite` and `farneback`.
- New setting `TEMPORAL_FLOW_BACKEND` (`lite` | `farneback` | `auto`) with safe fallback to `lite` when OpenCV/numpy is unavailable or runtime flow fails.
- Added Farneback tuning settings:
  - `TEMPORAL_FARNEBACK_PYRSCALE`
  - `TEMPORAL_FARNEBACK_LEVELS`
  - `TEMPORAL_FARNEBACK_WINSIZE`
  - `TEMPORAL_FARNEBACK_ITERATIONS`
  - `TEMPORAL_FARNEBACK_POLY_N`
  - `TEMPORAL_FARNEBACK_POLY_SIGMA`
  - `TEMPORAL_FARNEBACK_FLAGS`
  - `TEMPORAL_FLOW_MAG_REF`
- Runtime output now includes `flow_backend` and `flow_backend_requested` in `extra.temporal_anomaly`.

## 8) Cross-Camera ReID MVP (2026-03)

- Added `core.PersonTrackFeature` to store track-level identity features (appearance/gait/face embeddings) linked to events.
- `event_report` now auto-upserts track features for personnel events when identity or embeddings are available.
- Added API endpoint: `GET /api/personnel/reid/search/`
  - Query by `event_id` or `identity_id`
  - Supports `window`, `min_score`, `limit`, and same-device exclusion.
- Added personnel page entry (Beta) for cross-camera candidate retrieval.

## 9) Event Rule Engine MVP (2026-03)

- Added platform rule-engine config for event ingest:
  - `event_rule_enabled`
  - `event_rule_suppress_enabled`
  - `event_rule_window_seconds`
  - `event_rule_escalate_enabled`
  - `event_rule_escalate_threshold`
  - `event_rule_max_level`
  - `event_rule_use_identity`
  - `event_rule_event_types`
- `event_report` now applies a rule engine after type normalization:
  - window-based duplicate suppression
  - repeat-count based level escalation on anchor event
- Suppressed duplicates return response with:
  - `suppressed=true`
  - `event_id` (anchor event id)
  - `suppressed_event_id`
  - `rule_engine` runtime payload
- `/system-config/` now exposes the rule-engine settings for online tuning (load/save via `/api/worker-config/?scope=platform`).

## 10) Evidence Chain Hash + Export Signature MVP (2026-03)

- `event_report` now writes `extra.evidence_chain` (v1) for new events:
  - `event_sha256`
  - `snapshot_sha256`
  - `chain_sha256`
- `GET /api/events/export/` now appends evidence columns:
  - `evidence_event_sha256`
  - `evidence_snapshot_sha256`
  - `evidence_recording_sha256`
  - `evidence_chain_sha256`
- Export response now includes integrity headers:
  - `X-Evidence-Export-SHA256`
  - `X-Evidence-Export-Chain-SHA256`
  - `X-Evidence-Export-Signature`
  - `X-Evidence-Export-Signature-Alg`
  - `X-Evidence-Export-Signed-At`
  - `X-Evidence-Export-Row-Count`
- Added verification endpoint:
  - `POST /api/events/export/verify-signature/`
  - validates signature using `file_sha256 + chain_sha256 + signed_at + row_count + query`.
- Added historical backfill command:
  - `python manage.py backfill_event_evidence_chain`
  - useful options: `--force --include-recordings --start 2026-03-01 --end 2026-03-06 --limit 5000 --dry-run`
- Added offline verification script:
  - `python scripts/verify_export_signature.py --csv <file> --signed-at <header> --row-count <header> --chain-sha256 <header> --signature <header> --query 'scope=traffic' --secret <secret>`
- Signature key source:
  - `EVIDENCE_EXPORT_SIGNING_SECRET` (preferred)
  - fallback to `INGEST_SIGNING_SECRET`
- Optional recording digest in export:
  - query: `include_recording_hash=1`
  - default can be controlled by `EVIDENCE_EXPORT_INCLUDE_RECORDING_HASH`.
