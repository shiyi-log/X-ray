# X-ray 项目约定

当前应用源码以 `ad90a0f4c5d58adab703ecfe25bf268321f5e44a`（v0.14.12）为基准。后端为 Python 3.13、Django REST Framework 和 Celery，前端为 Vue/Vben。已部署环境及数据独立于本次源码切换。

## 文件职责

| 文件 | 职责 |
| --- | --- |
| `AGENTS.md` | 任务边界和代理入口 |
| `skills/xray-manager/SKILL.md` | 项目任务流程 |
| `docs/project-ledger.md` | 追加式任务记录 |
| `docs/progress.md` | 验证门禁及历史证据 |
| `docs/version-record.md` | 历史版本和发布记录 |
| `tests/acceptance/matrix.json` | 历史验收矩阵 |
| `frontend/UPSTREAM.md` | Vben 来源和授权 |
| `backend/uv.lock`、`frontend/pnpm-lock.yaml` | 应用依赖锁 |

项目自有代码适用 AGPL-3.0-only。保留 Vben 的 MIT 许可、第三方声明和锁文件。3x-ui 的 GPLv3、来源清单及验收只适用于对应的历史源码和记录。

## 安全和运行边界

- `archive/`、Shop、`vue-shop-admin`、`shop-xray-installer` 不得进入读取、构建、测试、打包或运行时输入。
- 源码核验不启动 Django 服务、Xray、安装器或容器。使用临时依赖环境，保留用户工作树和所有现有运行状态。
- 默认只允许新建临时 SQLite 测试数据库。历史 Django 测试配置要求 PostgreSQL，只有当前任务明确批准全新专用测试环境后才执行对应数据库门禁。旧 PostgreSQL 或 Redis 遗留栈不能用作新测试环境。
- 仅限经授权的 [v0.0.23 GitHub 安装器发布](release.md#v0023-一次性本机发布)，维护者可在本机执行组织首发和原样镜像。项目 Actions 保持只读。此授权不适用于其他版本、启用写入工作流或生产操作。
- 启动服务前查端口所有权和登记。真实 AWS/SWAS 写入、SSH、公网探测、真实设备验收、生产主机、删除、静态 IP 释放和发布要求任务级授权。AWS 只能使用 Lightsail。
- 保留账户、会话、CSRF、撤销和恢复维护屏障。有效管理员会话内无需近期身份验证，已绑定的登录验证器继续生效。禁止在参数、日志、仓库、截图和证据中写入密码、私钥、原始 URI、Cookie、凭据和令牌。

## 验证与审计

- 修改前读取入口、台账、进度、相关源码、状态、差异和工具链。写入台账任务定义，明确范围、排除项、风险、授权和回退。
- 行为修改先增加聚焦测试。源码门禁包括 `git diff --check`、边界检查、依赖锁验证、聚焦测试和脱敏秘密扫描。
- `.github/workflows/ci.yml` 运行只读源码检查。`scripts/check-local.sh` 是旧版完整集成门禁，需要经过核准的独立 PostgreSQL、Redis、监听、容器和浏览器环境。
- 使用 `passed`、`failed`、`blocked`、`not-run` 或 `risky_not_executed` 记录状态和精确退出码。运行、数据库迁移、真实流量、真机、生产各有独立验收。
- 台账使用带偏移的 ISO 8601 时间，项目时区为 Asia/Shanghai。历史记录仅追加更正。源码恢复不创建发布、不迁移应用数据，也不恢复旧凭据、撤销状态或云操作。
