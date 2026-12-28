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

## 源码检查与主线同步

正式源码和 GitHub Release 来自 [组织仓库](https://github.com/shiyi-work/X-ray)，[个人仓库](https://github.com/shiyi-log/X-ray) 用于功能分支和单向镜像。GitHub 显示组织仓库为个人仓库的 Fork。自动化核对两端名称、数字 ID、公开范围和实际 Fork 关系。迁移、改名或改变可见性后，应先重新评审配置。

1. 人工维护者从最新 `upstream/main` 创建功能分支，在本地验证后推送到个人仓库，向组织 `main` 提交 PR。禁止直推组织主线。受项目 [AGENTS.md](../AGENTS.md) 约束的自动化任务默认仅在当前 `main` 工作，不创建或切换分支。跨仓 PR 由维护者处理，用户另有明确指示时按相应范围执行。
2. `ci.yml` 在组织仓库执行只读的 Python 和 Vue 源码检查，PR 不接触发布环境或镜像授权。核对最新提交和合并候选、独立审查、指定 PR Agent、两项 CI 和未解决的讨论。检查未完成时不合并。默认 Squash 合并。
3. 组织 `main` 更新即触发只读的 `sync-main.yml`，持续核对两端最新提交，最长等候约 20 分钟。组织镜像控制器独立调度，按 5 分钟间隔检查 X-ray，实际启动时间取决于 GitHub 调度。若个人主线落后，控制器创建或复用从组织主线到个人主线的审核 PR。核实指定审查与分支保护后只做快进，不点击个人 PR 的合并按钮。若个人端已有独立提交，停止并调查。
4. 快进本地 `main`，核对三个主线 SHA。按组织 PR 实际合并记录、源 SHA 和工作树占用情况清理本次功能分支。同步不删除其他分支、历史标签或发布。

### 镜像授权和补跑

共享 GitHub App 的密钥只由组织私有控制器持有。控制器分别申请限定到组织或个人 X-ray 的短期授权，读取项目元数据，不检出或执行项目代码。项目工作流使用只读授权，禁止在项目中存放共享密钥。工作流变更须先在控制端复核并登记相应文件摘要，否则自动快进暂停。主线同步不写入标签或发布。

实际验收要走组织 PR。核对合并前后的主线、个人审核 PR 的来源 SHA、指定 PR Agent 的结论和目标仓库规则记录。应由镜像 App 执行快进，保留组织原始提交。手工改引用、无变更检查或只读比较不计为自动写入验收。

如果超时或发现分叉，先核对两端实际 SHA、镜像 PR 以及控制任务的授权和运行日志。修复后先在控制端补跑 X-ray 同步，再从组织项目受保护的 `main` 手动运行 **X-ray main mirror** 复核。仅在确需人工恢复且已获授权时，使用以下本地流程。GitHub CLI 使用操作者已登录身份，不导出凭据。

```bash
(
  set -e
  test "$(git branch --show-current)" = main
  changes=$(git status --porcelain)
  test -z "$changes"
  git fetch --atomic --tags upstream
  git merge --ff-only upstream/main
  test "$(git rev-parse HEAD)" = "$(git rev-parse upstream/main)"
  python3 scripts/sync_main.py --local
  git fetch --atomic --tags origin
  git fetch --atomic --tags upstream
  git rev-parse main upstream/main origin/main
  test "$(git rev-parse main)" = "$(git rev-parse origin/main)"
  test "$(git rev-parse main)" = "$(git rev-parse upstream/main)"
)
```

审核开始时间必须晚于该 PR 的创建时间。跨 Fork 检查未附 PR 编号时，人工补跑还要确认该提交唯一关联本次审核、目标主线在审核前已到达该基线，并在完整的 PR 时间线中核实本次检查期间指定机器人添加的工作量标签。若创建和审核开始在同一秒，或关联证据不全，先在现有 PR 上重新请求审核。写入前重新核实最新检查、讨论和两端引用。

不带选项的 `python3 scripts/sync_main.py` 仅比较，`--wait` 只读等待同步。使用 `--local` 恢复时，脚本等待指定 App 完成审核，中性结论仅接受完整的“未发现重大问题”或已识别且明确无重大问题的完整报告，并须 GitHub 判定可合并。仅允许已核实的路径和变更类型提示，须与报告总数相符。快进前另行核对审核 PR 的两端 SHA、审查结论和所有讨论的解决状态。无法读取完整记录、出现新格式、存在阻断意见或未解决讨论时，停止并复核。不接受缺失、失败、跳过或过期结果。发生超时或并发更新后，先核实两端实际状态，再补跑。重新执行时复用已有审核 PR 和已同步内容。若分支刚更新，脚本会有限等待 GitHub 刷新 PR 的来源和目标提交，再核实最新审核。旧 PR 已关闭时重新查找匹配分支的 PR。持续不符时停止，不将个人分支合回组织主线。

## GitHub 安装器发布

当前项目禁止发布写入。组织仓库的 [X-ray release preflight](../.github/workflows/release.yml) 只允许维护者从受保护的 `main` 手动运行。填写 `tag` 和 40 位 `sha`，只运行 `plan`。检查既有发布时，填写标签实际指向的提交，允许当前主线领先。预检不创建标签、不构建、不上传，即使设置变量也无法从此工作流发版。只读授权和匿名查询可能看不到草稿。预检只能核对可见记录，无法证明不存在同名草稿。若提示镜像待同步，需单独跟进。

[发布与镜像模板](workflow-templates/release.yml) 位于 Actions 目录之外。须先取得明确授权，更新项目约定并另走 PR 审查模板、测试和权限后，才可启用写入。下列步骤仅用于未来获准的 GitHub 安装器发布。生产部署、容器注册表、云资源和数据库操作仍须分别授权。

- 发布前走版本 PR，同步 `VERSION`、版本元数据、安装器引用及 `CHANGELOG.md` 首节。使用 `vMAJOR.MINOR.PATCH` 或 `-beta.N`，记录组织 `main` 完整提交 SHA。不得挪动已有标签或复用已发布版本号。
- 新正式版必须高于组织仓库当前标为 Latest 的版本。按主、次、修订号逐段比较数字，保留重置版本序列之前的历史记录。构建或上传期间若出现更新的正式版，停止后续写入，保留已有草稿并人工核对。既有发布的核验及镜像不受此递增条件限制。
- 模板将所有版本串行处理，避免多个任务同时修改最新版本。运行前选择受保护的 `main`，先按上述方式执行预检。
- 只有明确授权写入时才开启组织仓库变量 `XRAY_RELEASE_ENABLED=true`。将组织发布环境 `xray-release` 限定在 `main`。选择 `publish` 时要求输入提交等于本次检出的组织主线，并核对该 SHA 对应的主线推送 CI 中两项检查均成功。正式打包使用 `scripts/package-installer-release.sh`，生成安装器归档、发布清单和 `SHA256SUMS`。写入阶段用对应仓库的授权重新查找并核实已有草稿。创建缺少的附注标签和草稿，上传、回读并校验原始文件，正式发布前再检查草稿、附件和标签原始对象。
- 发布成功后显式调用主线同步和版本镜像，复用组织附注标签对象、标题、原文、预发布状态和原始附件。不会依赖自动令牌触发后续事件。两端各自回读发布记录和文件摘要，不重建个人版。镜像失败时保留组织发布。用 `mirror` 单独重试已发布的相同版本，确认两边最新版本符合预期。任务结束后关闭写入变量并停用发布工作流。镜像发布前重新读取两端最新版本。个人端落后时仅允许把组织最新版本标为 Latest。若个人端独自领先，或已镜像组织当前最新正式版但个人 Latest 指向不符，停止并保留现有附件，人工核对。补跑历史版本时允许个人 Latest 暂时落后，不改变其指向。
- 已有同名不同对象、文件摘要或元数据冲突时停止。不要覆盖或删除已有附件。若组织草稿已有归档，重试可从归档恢复缺少的清单和校验文件。首次上传归档前若运行器丢失，应先核实构建产物和发布状态，再决定如何恢复。历史记录需要更正时走更正 PR，按需发布新版本。

## 前端热更新与生产边界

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
