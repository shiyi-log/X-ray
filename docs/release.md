# 发布与应用回退

## 发布

先在 registry 中构建并验证 backend/frontend 镜像，记录两个不可变 digest。服务器的受限配置文件指向这些 digest，然后执行：

```bash
deploy/scripts/release.sh \
  --version 0.14.5 \
  --digest sha256:<backend-image-digest> \
  --config /etc/xray/config.env \
  --compose deploy/compose/production.yml
```

`--digest` 必须与配置中的 backend 镜像完全一致，`--version` 必须与仓库 `VERSION` 一致。脚本不接受 tag-only 镜像。发布前的备份失败、迁移计划失败、worker 无法排空或迁移检查失败都会阻止镜像切换。

## 标准开发与发布顺序

1. 核对远端身份，获取组织仓库 `shiyi-work/X-ray` 最新的 `main`，记录完整提交。
2. 在 Mac 上开发、测试并提交，保留不属于本次交付的本地修改。
3. 将候选提交推送到个人仓库 `shiyi-log/X-ray` 的功能分支。
4. 从该分支向组织仓库的 `main` 创建 PR。
5. 依次完成独立 Codex 审查、指定 PR Agent 审查和 CI 核验，确保检查对应本轮候选与基线。
6. 检查通过后合入组织主线，回读实际合并提交。
7. 从组织主线快进本地 `main`，确认候选已合入且分支头未变化后清理本次功能分支。
8. 合并提交的源码 CI 通过后，在组织仓库创建附注标签并发布 Release。
9. 按个人仓库保护规则审核同步，确认不存在分叉后将个人 `main` 快进至同一提交。
10. 同步同一附注标签对象到个人仓库，核对标签对象与解引用后的提交。
11. 同步组织 Release 标题、说明和已核验的三份附件到个人仓库，保留正式发布状态。
12. 核对两仓与本地的主线、版本、标签，并重新下载两份 Release 的附件比对校验值。

以上操作按获准交付顺序执行。若发现引用意外变化、检查未通过、版本冲突或同步失败，先回读状态并保留已完成阶段，不强推、不移动既有标签。保持发布和部署工作流停用。

## GitHub 版本发布与前端热更新

在 `main` 合入版本变更且源码 CI 通过后，给该提交创建与 `VERSION` 一致的不可变附注标签。
对该提交的干净源码副本运行 `scripts/package-installer-release.sh`，生成安装器归档、
发布清单和 `SHA256SUMS`，校验后上传到 GitHub Release。发布工作流保持停用。

安装器入口与 `XRAY_INSTALLER_REF` 固定到同一发布标签。公开仓库支持匿名下载，命令、
日志与 URL 禁止保存访问凭据。本项目当前从 `v0.0.1` 开始新版本序列，旧标签保留作为历史。
已部署环境的升级仍然使用独立受信任版本目录。

管理台前端使用同源 `HEAD /` 请求比较 `ETag`/`Last-Modified`。生产切换到新的
不可变 frontend 镜像后，已打开的管理台会提示刷新；这只代表浏览器静态包热更新，
不会替代数据库迁移、备份、worker drain 或 `release.sh` 的完整生产发布流程。

发布证据至少记录 Git commit/tag、两个镜像 digest、Compose config 摘要、备份 manifest、迁移计划、门禁结果和操作者审批。任何输出进入 `artifacts/acceptance/<version>/` 前都要脱敏。

## 升级后的运行核对

- 服务器状态同步开启后，调度器每分钟检查一次是否到期，实际间隔使用系统设置。受管 Lightsail 默认 Shadowsocks 服务有可用配置和活动订阅时，后台还会核对节点的公网 IPv4 端口和节点内代理服务。管理机无法使用 IPv6 时，不能据此判断 IPv6 故障。客户端所在网络的可用性需要另外验证。
- 已健康节点首次检查失败时，用新连接复验一次。持续失败的节点退出当前订阅，服务恢复后即使 IP 没变也会补回。停机确认后撤下节点。最后一个可用节点下线时，旧订阅版本失效，待节点核验通过后恢复。
- 如果开机或普通重启已获 Lightsail 成功回执，且仅健康检查失败，下一次到期时会尝试复核原操作。原操作须已等待至少一分钟，且目标、回执和配置一致，无其他在途操作。复核不会重新开机或重启。每日开机还须核对同一轮的停机快照和新动态 IPv4。回执不全时请在操作中心核对。

- 两个投递容器各常驻一个 Django 命令进程。检查空闲时进程是否稳定、队列中最早未投递事件的等待时间和投递失败情况。空闲轮次不打印计数。原有命令省略 `--poll-interval` 时仍只运行一轮。
- `XRAY_OUTBOX_INTERVAL_SECONDS` 和 `XRAY_SECURITY_OUTBOX_INTERVAL_SECONDS` 是各自的基础轮询间隔，单位为秒，取正整数，默认 2。默认空闲等待依次为 2、4、5 秒，投递后恢复 2 秒。自定义基础间隔超过 5 秒时保持该间隔。退出信号会等待当前批次结束。
- 从各服务内部访问 `/health/ready`。管理服务要求数据库和 Redis 都可用，订阅服务只检查数据库，不应为了通过检查而将订阅服务接入队列网络。`/health/live` 仅表示进程存活。
- 每 5 分钟检查一次已删除节点上的遗留隔离任务。只处理运行中、租约过期超过 5 分钟且超过 10 分钟未更新的记录，每次最多 100 条。两个节点状态都为 `DELETED` 且已释放配额时，任务记为 `CANCELLED` 并追加 `operation.cancel.node.quarantine` 审计。核对原因 `QUARANTINE_TARGET_DELETED`，不将取消计作隔离成功。应用回退保留这些终态及审计。
- 在相近业务量下比较升级前后的主机 CPU steal、两个投递容器的 CPU 时间增量和事件等待时间。若宿主机调度等待仍高，先确认管理主机的云平台和实例归属，再核对该实例的资源指标。受管节点和管理主机应分开统计。

## 回退

应用回退使用已验证的上一版本镜像配置：

```bash
deploy/scripts/rollback.sh \
  --version 0.5.0 \
  --config /etc/xray/previous-images.env \
  --compose deploy/compose/production.yml
```

回退脚本只排空 worker 并切换应用镜像，不调用 `pg_restore`、不反向迁移，也不修改撤销记录、Token tombstone、已失效凭据、云操作结果或安全事件。若上一版本无法读取当前 expand/contract schema，保持维护模式并停止，不允许以旧数据库覆盖当前库。

## 失败处理

- worker drain 超时：检查 Operation 和 provider request ID，完成对账后人工恢复 consumer 或重试发布。
- 迁移失败：保持旧应用或维护模式，保存错误和迁移状态；通过向前修复迁移处理。
- 新镜像健康检查失败：保持数据库原状，使用上一组 digest 执行应用回退。
- 撤销/云结果不明：保持 SecurityBarrier 关闭、节点隔离和 worker 云写禁用，按事故手册对账。

Git 层使用阶段标签或 `git revert <commit>`。禁止强推、硬重置和删除安全历史。
