# X-ray 管理平台

一个独立、开源、面向单管理员自托管的 X-ray 管理平台。前端基于 Vben Admin 二次开发，后端使用 Django REST Framework；AWS Lightsail 与阿里云轻量应用服务器 SWAS 同时纳入第一版。

本仓库使用自己的超级管理员、PostgreSQL、Redis、密钥、域名、控制服务器及发布流程。Shop 相关仓库仅作只读业务参考，不是本项目的依赖，也不属于本项目改造范围。

管理员可在系统设置中绑定验证器。未绑定时用密码登录，已绑定时需再输入
验证器生成的动态验证码。在有效管理员会话内执行操作，
无需定时重新验证身份。服务端继续校验登录状态、会话有效期、撤销状态和 CSRF。

总览的订阅池数量包括活动的已签发和待签发记录，排除已移出订阅池的历史记录。
总览、订阅池与服务器管理在页面可见时每 30 秒读取最新状态，回到页面时也会刷新。
服务器状态同步在系统设置中单独启用，默认关闭。生产环境启用后，系统还会通过受管
Lightsail 节点检查 Google 连通性。**IPv4 连续 3 轮失败会撤下整台服务器的全部入口，
对使用动态 IPv4 的服务器，每次故障自动尝试一次停机再启动。** 这会中断现有连接，
原 IPv4 可能无法保留。恢复流程与每日重启独立，详见[检查与恢复规则](docs/subscriptions.md#服务器状态同步与故障恢复)。
订阅池的健康数还要求当前配置和凭据版本一致，并有对应的健康检查记录。

订阅池每行的“删除”会立即提交，不再弹窗要求输入确认文字。已签发的旧链接
立即失效，待签发记录不再允许签发。通过“查看清理进度”核对关联节点的处理结果。
节点清理未确认时，已导入配置的客户端可能仍可连接。请在操作详情中查看原因，
确认条件恢复后重试未完成项。删除后可以复用名称，历史记录和撤销证据保留。单个 Token 撤销与服务器删除
仍需预览并确认。详见[订阅撤销手册](docs/runbooks/subscription-revocation.md)。

## 当前源码

当前版本为 `v0.0.23`。应用使用 Python/Django 与 Vue/Vben，恢复的历史源码基准为
`ad90a0f4c5d58adab703ecfe25bf268321f5e44a`（旧版 `v0.14.12`）。CI 继续只运行源码验证。
历史发布、部署和验收记录见 [版本记录](docs/version-record.md) 和
[进度记录](docs/progress.md)。

## 目录约定

```text
backend/       Django API、领域模型、云适配器、Celery
frontend/      新项目自有的 Vben 应用及必要的工作区包
installer/     新项目自有安装、配置、验证与凭据撤销工具
deploy/        Compose、Nginx、备份和发布配置
docs/          规格、分阶段计划、接口与运维文档
tests/         跨服务契约和端到端测试
archive/       本机参考归档，禁止提交、构建、发布或运行时引用
```

前端固定参考 Vben `v5.7.0` / `63a38dce49ba109f61607994e21ba921d8e970e9`，精确来源、许可证和保留包见 `frontend/UPSTREAM.md`。原先遗留的根目录 `nodes/`、`xray_service/`、`static/` 仅是空骨架，不视为可运行系统。

## 执行边界

需要对象存储时，先核对[新加坡 Lightsail 对象存储约定](docs/project-conventions.md#新加坡-lightsail-对象存储)。本项目只使用 `X-ray/` 前缀。

本地与 CI 使用专用测试数据库及模拟云适配器。真实云验收需要另行确认测试账号、区域、套餐和预算；资源删除与 IP 释放单独授权。GitHub 源码发布和安装器资产使用不可变版本标签；生产服务器仍需按 `docs/release.md` 使用不可变镜像摘要执行发布，GitHub Release 不等于生产部署。

`archive/` 包含此前按用户要求保存的完整 Shop 快照，可能含敏感信息。它仅保存在本机，父目录权限为 `0700`，不得加入 Git 或任何构建上下文。新服务从空数据库、新密钥和新管理员开始。

## 开源许可证

Copyright (c) 2026 shiyi-log and X-ray contributors.

本项目自有代码采用 **GNU Affero General Public License v3.0 only**
（SPDX：`AGPL-3.0-only`），完整条款见 [LICENSE](LICENSE)。
[组织源码与正式发布](https://github.com/shiyi-work/X-ray) · [个人同步仓库](https://github.com/shiyi-log/X-ray)。

允许使用、修改、分发和商业使用；分发，以及通过网络向用户提供修改后的程序时，
需要遵守 AGPL-3.0 对相应源码提供、许可证和版权声明等方面的要求。网络交互的
源码提供义务见许可证第 13 条。自托管修改版本时，请向远程交互用户提供获取
该运行版本相应源码的方式。

Vben 上游代码保留其 MIT 许可证及版权声明；Xray-core 使用 MPL-2.0，
其他第三方依赖按各自许可证使用。来源和适用边界见
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 和
[frontend/UPSTREAM.md](frontend/UPSTREAM.md)。仓库开源不代表生产部署或真实云验收完成，
当前能力与限制仍以本页当前状态和验收记录为准。
