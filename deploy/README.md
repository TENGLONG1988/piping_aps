# 生产部署与运维检查清单

## 1. 启动方式（二选一）

### 方式 A：Docker 部署
```bash
docker build -t piping-aps:latest .
docker run -d --name piping-aps --restart unless-stopped \
  -p 127.0.0.1:8787:8787 \
  -e APS_COOKIE_SECURE=1 \
  -e APS_ADMIN_PASSWORD='请替换为强口令' \
  -v /data/piping_aps/storage:/app/storage \
  piping-aps:latest
```

### 方式 B：Linux systemd 部署
```bash
sudo cp deploy/aps.service /etc/systemd/system/
sudo cp deploy/aps-backup.service deploy/aps-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now aps.service aps-backup.timer
```
在 `/etc/systemd/system/aps.service` 中建议配置：
- `Environment=APS_COOKIE_SECURE=1`（搭配 Nginx HTTPS 时强制 Cookie `Secure`）
- `Environment=APS_ADMIN_PASSWORD=<强口令>`（首次初始化管理员密码）

## 2. HTTPS 反向代理
- 参考 `deploy/nginx.conf` 配置 TLS 证书与 `X-Forwarded-Proto https`。
- 后端会自动识别 `X-Forwarded-Proto: https` 或 `APS_COOKIE_SECURE=1`，为 `aps_session` Cookie 自动追加 `Secure` 标记。

## 3. 上线后必做安全与健康校验
1. 登录预置管理员 `wangtenglong@wison.com`，若系统提示仍在使用默认密码，立即在界面修改密码。
2. 健康探活：`curl -sf http://127.0.0.1:8787/api/health` 应返回 `{"ok": true, "db": "ok", ...}`。
3. 备份校验：`python3 tools/db_backup.py list` 确认定时热备文件生成，建议同步异地备份。
4. 访问日志：默认轮转输出到 `storage/logs/access.log`（JSONL，单文件 10MB 轮转）；容器环境可设 `APS_ACCESS_LOG=stdout`。
