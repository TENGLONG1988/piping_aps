# 开放集成、扫码报工、主动告警与扩容指南

## 1. MES / ERP 开放 API（Bearer Token 鉴权）

在服务端设置环境变量 `APS_API_TOKEN=<强随机密钥>` 后自动启用 `/api/open/*` 接口（无需浏览器 Cookie 或 CSRF 头）：

- `GET /api/open/batches`：列出当前活跃批次（加 `?include_archived=1` 包含归档批次）
- `GET /api/open/schedule?batch=F502-J001`：拉取完整排程视图（汇总、设备负荷、托盘齐套、约束校验、原料级排程）与逐刀次 `detail_rows`
- `GET /api/open/reports?batch=F502-J001`：拉取报工进度、刀次报工明细与余料入库清单
- `POST /api/open/reports`：外部 MES 或工位扫码终端推送完工报工 / 余料登记

示例（推送刀次报工）：
```bash
curl -X POST https://aps.example.com/api/open/reports \
  -H "Authorization: Bearer $APS_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"batch":"F502-J001","device":"无齿锯","raw_no":"RAW-001","cut_no":1,"actual_start":"08:10","actual_end":"08:18","sign":"张三"}'
```

示例（推送余料入库）：
```bash
curl -X POST https://aps.example.com/api/open/reports \
  -H "Authorization: Bearer $APS_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"batch":"F502-J001","kind":"remnant","device":"无齿锯","raw_no":"RAW-001","remnant_no":"REM-001","remnant_len":1200}'
```

## 2. 主动告警推送（企业微信 / 钉钉 / 飞书 / 通用 JSON）

- 巡检维度：逾期托盘、超齐套窗托盘、硬约束冲突批次、超期未关闭异常、逾期未完工计划。
- 环境变量：
  - `APS_WEBHOOK_URL`：群机器人 Webhook 地址（按域名自动识别 `wecom` / `dingtalk` / `feishu` / `json`）
  - `APS_WEBHOOK_TYPE`：可选显式指定 `wecom | dingtalk | feishu | json`
  - `APS_ALERT_INTERVAL_MIN`：后台定时巡检间隔（分钟，如 `60`；默认 `0` 关闭）
  - `APS_AUTO_BACKUP_HOURS`：后台 SQLite 自动在线热备间隔（小时，如 `24`；默认 `0` 关闭）
- 手动接口：
  - `GET /api/alerts`（已登录用户可查实时预警摘要）
  - `POST /api/alerts/push`（管理员手动触发推送，传 `{"dry_run": true}` 可预览内容而不发外网）

## 3. 工位扫码枪报工模式

- 在「工人报工」页直接把光标定位到「扫码枪输入」框，兼容任意 USB / 蓝牙 HID 扫码枪（扫码后自动回车）。
- 支持扫描 `原料编号`、`图号` 或完整键 `设备|原料编号|刀次`；勾选「扫码即完工」时自动按刀次顺序取下一刀未报工记录并提交云端。

## 4. 大规模扩容路径（单车间 → 多车间高并发）

- 当前 SQLite 已开启 WAL + `synchronous=NORMAL` + 30s `busy_timeout` + 32MB 页缓存及高频复合索引，前端报工列表已支持分页（默认 100 条/页），满足单车间 10～50 人日常使用。
- 若未来扩展到多车间百人并发写：按 `server/schema.sql` 迁移至 PostgreSQL，并在 Nginx 后端挂多实例 WSGI/ASGI 进程（批次锁同步切换为 PostgreSQL Advisory Lock 或 Redis 分布式锁）。
