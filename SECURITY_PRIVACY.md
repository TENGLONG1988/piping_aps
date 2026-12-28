# 安全与隐私规范（Security & Privacy Moat）

本文件定义 `piping_aps` 仓库在 AI Agent 协作、公开仓库数据边界及生产部署时的最小安全基线。

## 1. AI Agent 最小权限与环境隔离

- **工作区物理隔离**：运行 AI Agent 时使用独立工作区或临时克隆目录，严禁直接挂载或授予写入权限给生产运行时目录与敏感配置。
- **敏感目录隔离**：将 Agent 工作区与以下路径严格分离：
  - `storage/`（业务运行数据与上传文件）
  - `APS异常看板/data/`（看板本地数据文件）
  - 数据库文件及生产环境凭据（`.env*`、秘钥、令牌）
  - 宿主机 SSH 私钥（`~/.ssh/`）
  - 企业微信（WeCom）浏览器配置与登录态目录（WeCom profiles）
- **最小权限原则**：仅向 Agent 提供完成当前任务所需的最小代码上下文与只读/分支级仓库权限；敏感操作须经过明确边界控制或人工确认。

## 2. 公开仓库数据边界规则

严禁向本公开仓库提交以下任何内容：

- 真实客户或生产排产工作簿（`.xls` / `.xlsx`）
- 数据库文件与导出转储（`.db`、`.sqlite*`、`.db-wal`、`.db-shm`、`.db-journal` 等）
- 环境变量与秘钥文件（`.env*`，仅允许脱敏模板 `.env.example`）
- 私钥、证书、凭据与访问令牌（`*.pem`、`*.key`、`credentials*.json`、`*secret*`、`*token*`）
- 真实线上企业微信文档 `docid` 与内部接口标识
- 企业真实邮箱地址、内部人员真实姓名或联系方式
- 个人/服务器本机硬编码路径（尤其是包含用户名或盘符的 Windows 绝对路径）

> 提交前请核查 `git status` 与 `git diff`，确认未意外带入上述数据。

## 3. 安全部署与认证卫生

- **强制覆盖默认口令**：生产与预发环境必须通过环境变量显式覆盖默认的 `APS_ADMIN_PASSWORD`，禁止使用仓库内的默认值启动对外服务。
- **HTTPS / TLS 与 Cookie 属性**：对外服务须置于 TLS 反向代理之后，确保会话 Cookie 保持 `HttpOnly` 与 `Secure` 属性。
- **保留内置防护**：不得在生产配置或代理层关闭或绕过现有的登录限流（rate limiting）与 CSRF 校验。
- **仓外备份**：数据库与上传文件的定时备份必须存放在 Git 仓库之外的独立路径（并由 `.gitignore` 阻止误提交）。

## 4. 历史遗留项与整改状态

- **已整改**：
  1. `server/auth.py` 已移除硬编码默认密码（未配置 `APS_ADMIN_PASSWORD` 时启动自动生成随机初始密码并告警，管理员邮箱通过 `APS_ADMIN_EMAIL` 配置）。
  2. `APS异常看板/sync_online_sheet.py` 已移除硬编码 `DOCID`，改为强制从环境变量 `WECOM_DOCID` 读取。
  3. 公网部署默认开启 `APS_REQUIRE_AUTH_READ=1`（`server/perf_hardening.py`），未登录业务接口返回 `401`、`/seed.js` 返回空桩；车间大屏通过独立只读 `APS_TV_TOKEN` 隔离。
  4. `APS异常看板/server.py` 默认仅绑定 `127.0.0.1`，删除操作自动归档至 `exc_deleted_archive` 表，非本机写操作与在线同步需 `APS_BOARD_TOKEN` 鉴权。
- **待仓库所有者审批后处理**：
  1. 仓库内现存的 `F502` 工作簿样例文件（用于六道闸黄金样本回归，移除前需替换为脱敏合成样本）
  2. `tools/test_home_dashboard.py` 中个别测试夹具保留的车间花名册姓名（用于验证车间大屏分组逻辑）
