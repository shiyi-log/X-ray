# 订阅强制撤销运行手册

## 适用范围

强制撤销同时使订阅 Token 失效，并尝试在每个相关节点上删除旧访问凭据。它不删除实例、不释放 IP，也不承诺清除用户设备已保存的历史订阅内容。真实云防火墙、远程 SSH、IPv4/IPv6 和公网数据面仍需单独授权验收。

## 状态含义

| 状态 | 可证明事实 | 不能声称的事实 |
| --- | --- | --- |
| `REVOKING` | Token 已 tombstone，发布已冻结，后台正在处理节点 | 节点旧连接已经全部失效 |
| `VERIFIED_REVOKED` | 固定 generation 已应用；旧凭据新握手被拒绝；旧持续会话关闭；正向控制成功 | 未测试传输、真实公网或客户端缓存已清除 |
| `QUARANTINED` | 防火墙回读和数据面证据证明节点整体被隔离 | 指定身份已从节点配置中精确删除 |
| `REVOCATION_UNCONFIRMED` | 精确撤销证据不完整，隔离也未充分确认 | 旧凭据失效 |
| `ISOLATION_UNCONFIRMED` | 云规则或数据面隔离证据不足 | 节点不可达 |

`PARTIALLY_SUCCEEDED` 必须保留红色风险提示和未完成节点；不得改写成“撤销成功”。已 tombstone 的 Token 始终返回 410，即使节点处理或 PublicationBatch 失败。

## 执行顺序

1. 在订阅池目标行点“删除”直接提交，操作不再弹窗或要求确认文本。已签发记录用 `DELETE /api/v1/subscriptions/{subscription_id}/`，待签发记录用 `DELETE /api/v1/access-profiles/{profile_id}/`。两者均要求有效管理员会话、CSRF 和 UUID `Idempotency-Key`。待签发记录若已签发，服务端拒绝过时的操作，需刷新列表后重新选择。已知的节点清理限制逐节点记录。请求无效或提交事务异常时仍保留原记录。
2. 返回 202 时，事务已冻结发布、将访问配置标为 `REVOKING`，创建撤销任务、发件箱事件和逐节点状态。已签发的链接和修订立即失效。未签发记录没有链接，响应为 `link_revoked=false`。响应中 `unconfirmed_nodes` 表示提交时不满足清理条件的节点数。该数值为零时仍需等待后台验证。点击“查看清理进度”跟踪后续结果。池列表使用 `in_pool=true` 在分页前筛选活动记录，未指定时仍可查历史。迁移 `subscriptions.0007_active_profile_name` 只对活动名称施加唯一约束，重建同名记录获得新 ID，旧链接不会恢复。
3. 后台按节点复核清理条件。协议不支持、缺少同协议对照、配置未同步或节点状态不满足时，保留凭据引用，将该节点记为 `REVOCATION_UNCONFIRMED`。本地预检失败不会发起远端操作或隔离该节点，其他满足条件的节点继续清理。已导入的客户端可能仍能连接。条件恢复后在操作详情中选择“重试未完成项”。
4. 通过预检后，后台捕获旧凭据持续会话证据。共享协议将全部旧共享引用纳入影响集，并为仍有效 profile 生成新代密钥。
5. 生成不含撤销身份的配置，使用严格递增 generation 调用 `NodeExecutor.apply_config(..., allow_security_rollback=False)`。
6. 对每个旧 credential_ref 发起全新握手，并关联持续连接关闭证据；同节点/协议/地址族/传输时间窗内的正向控制必须成功。
7. 实际执行阶段精确验证失败时，先使受影响修订 unusable 并排除节点，再调用独立 `node.quarantine` 操作。隔离异常保持 `REVOCATION_UNCONFIRMED`。

OperationStep 只保存节点 ID、generation、布尔结果和计数，不保存原始凭据、订阅正文或 Token。

## 接口兼容与回退

旧接口 `POST /api/v1/access-profiles/{profile_id}/force-revoke/` 保留严格的整批预检、预览和确认文本。单个 Token 的撤销也保留预览与确认。删除订阅池中的一条记录不会删除共享池。若新旧记录已重名，不能直接恢复旧的全局名称唯一约束。应用回退时保留数据库、审计与撤销状态。

## 共享协议影响

固定 Xray 版本下，Shadowsocks endpoint 使用共享密码。撤销任一引用该 endpoint 的 profile 时，旧共享密码对所有 profile 一起失效；仍有效 profile 获得新密码和新 generation，必须刷新订阅或重新导入。旧版预览列出受影响身份。直接删除后，未通过节点撤销能力检查的共享凭据须保持未确认，不能将其当成单设备凭据处理。

## 统计和刷新

总览 `counts.subscription_pool` 统计所有活动访问配置，每份只计算一次。它等于不带搜索条件的订阅池总行数。原有 `counts.subscriptions` 保留历史签发记录总数。页面可见时每 30 秒刷新，切回页面时同步。服务器状态同步由独立调度器每分钟检查一次，默认关闭，开启后默认间隔 60 分钟，可选 5–1440 分钟。云实例运行不代表订阅凭据已就绪。

## 失败处置

- SSH 或配置应用失败：禁止恢复含撤销身份的旧配置；立即执行发布失效与隔离流程。
- 云 API 写入结果不明：保留资源和配额，进入对账；不得重复创建、自动删除或释放 IP。
- 防火墙 ACK 但没有回读/数据面证据：记录 `ISOLATION_UNCONFIRMED`，不能记录 `QUARANTINED`。
- positive control 失败或只有超时：记录 `REVOCATION_UNCONFIRMED`；超时不是认证拒绝证据。
- 隔离任务读回异常且租约仍有效时，记录隔离未确认并结束本次执行，避免持续阻塞后续状态刷新。不得自动重发云端变更。
- 重试只处理未到 `VERIFIED_REVOKED` 的节点；令牌失效检查点之后 `can_cancel=false`。

## 恢复与人工复开

恢复数据库后先进入 `MAINTENANCE`：有效订阅返回 503，普通云写和节点 start/reboot/reinstall 被拒绝。使用独立、追加保存的安全事件副本执行：

```bash
XRAY_ENV=production uv run --project backend python backend/manage.py \
  reconcile_security_state \
  --events /restricted/security-events.json \
  --expected-sequence <verified-sequence>
```

事件必须从 1 到 expected sequence 连续、digest 与既有记录一致，最后一条为已验证的 `RESTORE_VERIFIED`，且明确证明 `tokens_reconciled=true` 与 `credentials_rotated=true`。任一缺口、重放变更、文件错误或轮换证据不足都保持 `MAINTENANCE`。

隔离节点只允许人工复开：先在受限探测源验证所有历史撤销身份缺席、新凭据成功和 generation/hash 一致，再最小化开放规则并重复正反向探测。异常时重新隔离。客户端传入 `verified_restore=true` 没有授权效果。

## 本地证据与外部边界

本地固定运行时门禁：

```bash
XRAY_ENV=test \
XRAY_TEST_DATABASE_URL='postgresql://xray_test:xray_test_only_password@127.0.0.1:55432/xray_test' \
XRAY_REDIS_URL='redis://127.0.0.1:56379/0' \
XRAY_TEST_BINARY="$PWD/runtime/xray/v26.3.27/xray" \
XRAY_REQUIRE_FIXED_BINARY=1 \
backend/.venv/bin/pytest -c backend/pyproject.toml \
  tests/subscriptions/test_xray_revocation.py -q
```

该测试覆盖本机 TCP/无 TLS 的 Shadowsocks、SOCKS5、VMess、VLESS、Trojan，以及共享 Shadowsocks 旧配置的联动失效。UDP、TLS/证书、远程 SSH、真实 AWS/SWAS 防火墙、IPv4/IPv6 公网探测和 Shadowrocket 真机导入在获得具体授权前保持 `not-run` 或 `blocked`。
