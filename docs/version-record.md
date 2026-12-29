# 版本与回退记录

本文件是 X-ray 管理平台的可追溯索引。每个条目必须记录版本、提交 SHA、标签、迁移状态、门禁命令、证据路径和回退点；没有证据的外部验收不得写成 `passed`。

## 记录格式

| 版本 | 阶段 | 提交 | 标签 | 日期 | 迁移 | 本地门禁 | 外部验收 | 回退点 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 0.0.20 | 固定订阅链接、二维码、V2Ray 显式入口、节点匹配原因细分；CI 慢测超时修订 | PR #3 merge `dc31d17619c2f6de02aa41bc5e6753663e34aa55`；follow-up PR #4 candidate `6cef06d7a98946cf0e8742848851c3e5e1039d34` | `v0.0.20` tag/Release pending | 2026-12-21 | additive migration `subscriptions.0008_subscriptiontoken_encrypted_token`；nullable JSON envelope，旧 Token 不回填，升级前备份；应用回退不反向迁移 | 后端 disposable SQLite 10 focused passed；前端完整 207 passed、typecheck/build/lint passed；精确组织 main workflow_dispatch run `50693711104` Python passed、Vue 204 passed/3 timeout failed；follow-up 用例 timeout 修复本地通过，PR #4 CI pending | PR #3 已合并组织 main `dc31d176`，PR Agent pass；PR #4 承载 CI timeout 修正，待同 head 独立 review/PR Agent/CI。旧 digest-only 链接不能由管理员重新显示，现有客户端链接继续有效。production migration/deploy pending | `v0.0.19` 应用镜像/config；兼容 migration 只前向保留，不能恢复 Token 明文、撤销状态、审计或安全事件 |
| 0.14.12 | 订阅节点实际IP前置显示、管理节点双栈地址、恢复目标库检查 | source34fff784ecbff0d82d0ceda17846984bb0a2c04d | annotated v0.14.12已推送；Release446631467，workflow43808611452 success | 2026-11-16 | 无新增数据库迁移 | 精确CI43793611925 success，19/19；后端691 passed/1 Linux skip、前端118、E2E8；prefix focused19 passed | 三资产SHA/内外manifest一致，三镜像linux/amd64 digest已核验；root可信snapshot/catalog完成；在线升级5a79fc8d-97cc-4c89-8776-15c3ffdde457 SUCCEEDED/COMPLETE；现有Shadowrocket订阅刷新四IP前置显示已见证；全节点N2 IPv4失败，不能按单节点通过 | v0.14.11验证镜像/config；升级history/5a79fc8d-97cc-4c89-8776-15c3ffdde457.env；不恢复安全/撤销/云状态 |
| 0.14.11 | 订阅就地身份验证、订阅链接与小火箭复制入口；会话最小权限与公网 SNI 部署支持 | `d037899d15bcdb5a6f27d9255b27270be0a5d6fe` | annotated `v0.14.11` 已推送；正式 Release `445892040`，run `43691516917` success | 2026-11-15 | 无新增数据库迁移；仅会话表最小权限，保留 schema 和安全历史 | 精确源码 CI run `43690632106` / job `132740331004` success，19/19 gate exit0，后端667 passed/1 Linux-only skip、前端117、E2E8；本地完整gate的端口阻断保留，非本地全套通过 | Chrome真实0.14.10→0.14.11，job `51b28c61-b092-4092-b318-72f5a3eae5b9` SUCCEEDED/COMPLETE；统一/小火箭完整剪贴板匹配、显式轮换、旧链接及撤回后GET/HEAD410、测试profile撤回成功；十生产服务running/六healthy。三项Release资产digest/manifest/SHA256SUMS一致。证据 `artifacts/acceptance/0.14.11/production-release-20261115/`。本次备份加密checksum通过，未再次解密；最终逐资源账单unknown，预算见budget-proof-20261115 | `v0.14.10` 及 `/var/lib/xray/upgrade/history/51b28c61-b092-4092-b318-72f5a3eae5b9.env` 上一组镜像/config；只回退应用，不恢复已撤销 Token、会话、安全或云历史 |
| 0.14.10 | 前端在线升级、分配保存与撤销令牌地址刷新修复；正式生产发布 | `8f54917c0504ce3764897f44dae70818cc8aa75d` | annotated `v0.14.10` object `10530fc2d641279721ac364266cfee9798515e25`，peeled 到发布SHA；正式 Release `444685736`，run `43498766084` / job `132138714720` success | 2026-11-14 | 无新增迁移；保留撤销、安全和云历史 | 聚焦58 passed；精确SHA Delivery Gates run `43497335886` / job `132133782388` success，19/19门禁exit0，后端666 passed/1 Linux-only skip，前端97，E2E8；artifact `14072452435`实际SHA与GitHub一致 | 真实Chrome 0.14.9→0.14.10，job `013dcb3b-6c04-417d-b081-30677a7df144` SUCCEEDED/COMPLETE，刷新会话保留；一台Lightsail全生命周期、A撤回/B正控、token410和自动清理通过。三项Release资产独立下载/manifest/SHA256SUMS全部一致；证据 `artifacts/acceptance/0.14.10/production-release-20261114/`。逐资源最终账单unknown | 生产0.14.9历史digest/config：`/var/lib/xray/upgrade/history/013dcb3b-6c04-417d-b081-30677a7df144.env`；源码git revert发布提交，不恢复已撤销/安全/云状态 |
| 0.14.9 | 地区分配固定保存与三列布局；生产启动、公开订阅域名、日志脱敏、在线升级修复；移除 EC2 runner 路由 | 源码50c85c357e34834ec31aa4d99c32fcd5f48574a2已在main/origin，后续验收回执与Compose2测试修订待提交 | 线上内部候选0.14.9；未创建公开tag/Release，最终发布由0.14.10继承 | 2026-11-14 | 无新增数据库迁移；应用版本与 OpenAPI 元数据同步，保留既有 expand/contract schema | 保存/升级API/runner RED→GREEN；完整本地652passed8skipped，固定Xray/真实角色补跑23passed0skip，前端97passed、类型/lint/build/static0；run43491205361因Compose2省略false默认值的测试KeyError失败，修订门禁与资产待记录 | 生产0.14.9部署exit0；Chrome分配3列/手机1列/保存刷新通过；系统在线升级正常stepup+UI提交202→job9c85e3e6-c216-41ac-933a-53e028b54caa SUCCEEDED/COMPLETE，刷新session保持；此为同版本重部署。完整新Lightsail生命周期与费用仍in-progress/unknown | v0.14.8 或发布后对精确发布提交 git revert；应用只切换上一组已验证 registry digest，不反向恢复已撤销 Token、凭据、安全事件或云操作结果 |
| 0.14.8 | AWS Lightsail/SWAS 完整实例库存只读枚举、托管节点计数差异及每日审计 | `ae5b3afe3f6d32c47a906ccf7c385701f9a53fe9`（源码基线 `b1905bc16dd4b7f7f5be2f7193834c8ab3d7828c`） | annotated tag `v0.14.8` object `a6879bfc87f4482c72277f097c0d77d7be2ac0ad`，peeled 到 `ae5b3afe3f6d32c47a906ccf7c385701f9a53fe9`；GitHub Release `443342829` 于 `2026-11-12T18:18:42Z` 发布，非草稿/非预发布；run `43278431924`、job `131392980533` success | 2026-11-13 | 无新增数据库迁移；只读审计字段写入现有安全审计账本，不自动创建/删除资源 | 本地 `artifacts/acceptance/0.14.8/final-gates-20261112-r2/summary.tsv`：19/19 gates exit 0；JUnit 581（579 passed、2 skipped），前端 88、Playwright 8。最终远端精确 SHA Delivery Gates run `43253704305` / job `131306144155` completed/success，27 steps 全部 success；artifact `13961503065`，3,004,233 bytes，digest `sha256:cad3f341d60c75cdf739c631d7d1e97f31aaa2602103242d0e5709110c02c504`。收尾提交 `be95f501adb7b6504caa6393913b79f1785af9ef` CI run `43259720986` / job `131327425269` success，27/27；artifact `13962269772` digest `sha256:c09b7790a7b453d4cc4d478937217ae259fdd83921b2cd6659e5073dbde40431`。回执提交 `29c88c5a2c7e8cdf934aad99214bbfbef268d188` CI run `43281889283` / job `131405030145` success，27/27；artifact `13973492829` digest `sha256:3d57f96a523a55302927b1ceb036c9a0f285746f4f8099d7bd1b34b9deb0d164` | 正式 Release 三项资产 digest：`SHA256SUMS` `fdc0807469e5889f46183a03aa39341e824fe0b5deb9e5a275e4fba608ae51c9`、manifest `cbb173d1fbb37a387a4ab2c763c370c35b797762328f581fe98bba70d0ed8e38`、tar.gz `b540cc55cc11ad986d3290fb9b3b5cd27c72a4a6ade4c505ea9e5f75c07c6bd9`，与此前 streamed SHA-256/SHA256SUMS 核对一致。真实 AWS profile/CloudAccount 不匹配授权账号 `94a91b85428b`，真实 AWS 生命周期、订阅撤回正向控制、节点/IP、状态/流量与逐资源费用保持 blocked/not-run；生产 not-run | `v0.14.7` 或对最终发布提交执行 `git revert ae5b3afe3f6d32c47a906ccf7c385701f9a53fe9`; 不恢复 Token tombstone、撤销凭据、安全事件或云状态 |
| 0.14.7 | 流量采集失败退避与每节点原子租约；动态重启集成与池缩容回归 | 源码提交 `cfd9abe3dd2a4e2e227ef589d7843c9dcbac3089` 已推送 main | annotated tag object `1ff9f24ab9a59b9c69a33b0812808b3092511672` (`v0.14.7`) peeled 到 `cfd9abe3dd2a4e2e227ef589d7843c9dcbac3089`；GitHub Release `441542757` 于 `2026-11-11T10:30:51Z` 发布，非草稿/非预发布 | 2026-11-11 | `nodes.0008_managednode_usage_sync_retry`、`nodes.0009_managednode_usage_sync_lease` 均为 additive migration；应用代码可回退，数据库只前向保留字段 | 本地 `artifacts/acceptance/0.14.7/final-gates-20261111-release-r2/summary.tsv`：19/19 gates exit 0；JUnit 553（551 passed、2 skipped、0 failures/errors）；前端 88、Playwright 8；专用 PostgreSQL/Redis 55437/56384，卷保留。首个尝试因 PATH 解析到 pnpm 11.25.0 在 runtime gate exit 1，后续未运行；r2 使用锁定 pnpm 10.33.0 完整通过。精确 SHA Delivery Gates run `43000867669` / job `130456358096` success，完整门禁、证据上传和清理均成功；artifact `13846214995`，2,877,442 bytes，GitHub digest `sha256:3c61fb6fce92cdbb1452bf867edcd84c0067476e62a9f023541bf6d49e5f32d1` | Release workflow run `43004179718` / job `130467444753` success。Release 资产与远端 `SHA256SUMS` 一致：tar.gz `dcd7c96946fb2108802f1fe2d27f845c78d273e9a17fe895c8152c6e66f02d1b`、manifest `87ebc3409e8309af5de27c4a57563ca7147912ac5357fc568385d55a53d645c9`、`SHA256SUMS` `a550413e6fce5ecf3e37ed6a3d85793643cf3625ad46e9b78b90b51d4bece2bf`；manifest 的 version/tag/commit 与 0.14.7/v0.14.7/release commit 匹配。AWS 90 分钟窗口已过期；当前本机两个 profile 的 canonical account fingerprints 均不匹配授权摘要 `94a91b85428b`，Chrome 未发现 X-ray 登录标签，X-ray session/step-up/CloudAccount 无认证读回。真实节点/IP/健康/订阅/撤回正向控制、数量与流量核对、逐资源最终费用 blocked/not-run；生产部署未授权/未运行。GitHub 发布不等于真实 AWS 或生产验收 | `v0.14.6` 或 `git revert cfd9abe3dd2a4e2e227ef589d7843c9dcbac3089`；保留 additive migration、撤销墓碑、云操作和安全状态，不作反向迁移 |
| 0.14.6 | 已撤销 Token 墓碑下的池缩容删除修复；对账 AWS Operation、资源释放和订阅节点数量 | release source `1f8f8b84377f518164174f68245e556f0f8f0259` 已通过 Delivery Gates 并推送 main | annotated tag object `254a6a9c4af0c6691f7fc69308dd97b4ef50ebb0` peeled 到 `1f8f8b84377f518164174f68245e556f0f8f0259`；GitHub Release `439984636` 于 `2026-11-10T05:34:12Z` 发布，`draft=false`、`prerelease=false` | 2026-11-10 | 无新增数据库迁移；应用可回退 | `artifacts/acceptance/0.14.6/final-gates-20261110-r4/`：19/19 gates exit 0；JUnit 540（538 passed、2 skipped）；前端 88、Playwright 8。Delivery Gates run `42760469328` / job `129644696187` 与 Release workflow run `42762908619` / job `129652586153` 均 success。远端验收 artifact `13736944710` 上传完成，digest `sha256:ce50a1e186fc7f3cea2cc0754b933bf2c981e86b358421b9761dd6d83691475f` | Release 资产 streamed SHA-256 与 GitHub digest 和 `SHA256SUMS` 内容一致：tarball `1312a0660a8b2b3335bece5e0e82bfd0df77234e80c7b85a7f2431d316932b66`、manifest `eeacaac3678fbae113a68dca1fdf7da25a69431ea41706243bd5fe3d6bc3febc`、`SHA256SUMS` `9bb935727a22b0871e1d30ec6a5a1f46de3e65f9ca9f200a62cc834397761725`；manifest 的 version/tag/commit 与 0.14.6/v0.14.6/release source 匹配。AWS 标准 Token 撤回与池删除 Operation `3dfd0491-097b-49ec-9200-504bc50994a3` 已读回 SUCCEEDED，provider 缺失、quota/NodeResource 释放、GET/HEAD 410、订阅数量 `0/0/0/0`；profile 级节点撤回正向控制及逐资源最终账单仍 blocked。SWAS、真机、公网探测和生产 not-run；GitHub Release 不代表生产部署 | `v0.14.5` 或对 release source `1f8f8b84377f518164174f68245e556f0f8f0259` 执行 `git revert`；不反向迁移、不恢复 Token 墓碑、凭据、安全事件或云状态 |
| 0.14.5 | 节点池/每日重启、动态 IPv4/健康/流量与订阅回归；修复 outbox dispatcher 的 Celery app 绑定、资源账本释放状态、撤回 Token 发布处理及订阅路径日志脱敏 | `e38b48b5f4b63795595ed9ff52f10a76b91ffb6f` 已推送 main | annotated tag object `780919d3512c937ef1e7483f6fc4b138a4e0020d`；`v0.14.5` peeled 到 `e38b48b5f4b63795595ed9ff52f10a76b91ffb6f`；GitHub Release `439611923` 已于 `2026-11-10T04:34:27+08:00` 发布，非草稿/非预发布 | 2026-11-10 | 无新增数据库迁移；应用可回退 | 本地业务候选 `artifacts/acceptance/0.14.5/final-gates-20261110-r3/`：19/19 gates exit 0，JUnit 533（531 passed、2 skipped），前端 88、Playwright 8；修复门禁 `final-gates-20261110-r6/`：19/19，JUnit 534（532 passed、2 skipped），前端 88、Playwright 8。Delivery Gates run `42681779767` / job `129377918267`（tag 源码）和 run `42692116452` / job `129414242630`（main 脚本修复）均 success；Node.js 20 deprecation warning 未影响结论 | Release workflow run `42694179688` / job `129421511925` success；Release 指向 `e38b48b5f4b63795595ed9ff52f10a76b91ffb6f`。远端 tarball SHA-256 `662c6ca60b4acd4913fc5d02de1018f2508a987c9f7b8db6ddfd83883f81740e`、manifest `011a928b83b541364b98a6ad132a772e95aec9afe2d58303179e8e0683905aba`、`SHA256SUMS` `91dcd60d0c8187327241557c31e8a00cdc6f2ab3584721748d183cc1b9e24f86` 与 GitHub asset digest 和校验文件内容一致。AWS 范围内重启/IP/健康/订阅/流量及节点计数读回见验收矩阵；profile 级撤回正向控制、旧删除 Operation 部分成功且修复未在 AWS 重跑、资源级最终账单未知，因此完整 AWS 验收仍 blocked。清理约在 2026-11-10 02:34+08，晚于授权截止约三分钟；SWAS、真机、公网探测和生产未运行 | `v0.14.4` 或对本阶段提交 `e38b48b5f4b63795595ed9ff52f10a76b91ffb6f` 执行 `git revert`；不反向迁移、不恢复 Token 墓碑、凭据、审计或云状态 |
| 0.14.4 | 定时节点生命周期自动化、IP/健康/订阅对账及回归测试 | `68754381323d0ede33eb2bc1a059cf30f37398a3` 已推送 main | annotated tag `v0.14.4` 已推送，peeled 到 `68754381323d0ede33eb2bc1a059cf30f37398a3`；GitHub Release `438046647` 于 `2026-11-08T05:10:01Z` 发布，非草稿/非预发布 | 2026-11-08 | 无新增数据库迁移；应用可直接回退 | 候选基线 `d1b413d` 的工作树 `scripts/check-local.sh` 通过：19/19 gates、JUnit 509 项（507 passed、2 skipped）、前端 84、Playwright 8；候选 Actions run `42442958213` 与 job `128615896104` completed/success；artifact `13602539193` digest `sha256:c624420c6f07e1796e500efe7a2651e408fd7df120b2808739819edb58b5acb0`。精确镜像构建包含在远端 delivery pipeline；job step API 的 in-progress 展示与 run/job success 不一致，见验收矩阵限制 | Release workflow run `42449659843` / job `128635959964` completed/success on `xray-actions-ec2-2x4-20261108-01`; downloaded `SHA256SUMS` contents and streamed asset hashes match: tar.gz `a5142d85a2b4b337701b90a7b6316b5a2a152e9bfac03c4ec7fbb97d1d1eaaea`, manifest `ff04106d304e712cbdc98e05879d62d4791fb2c40d1b5654c5e9bef19dbd44ce`, `SHA256SUMS` `1b247fe373e90835c127948859fc346e26e41b902aeab2c61d21e43ec09f21fe`. 真实 AWS/SSH/动态 IP/订阅/撤回/流量验收仍因管理员必须完成 TOTP 且专用 CloudAccount 尚未验证而 blocked/not-run；runner 实际累计费用未读取，账户级 Cost Explorer 不可归因 | `v0.14.3` 或 `git revert 68754381323d0ede33eb2bc1a059cf30f37398a3`；不反向迁移、不恢复 Token tombstone、凭据、安全事件或云状态 |
| 0.14.3 | 撤回运行时正向控制核验、fail-closed 与 lease/fencing 回归 | 源码及 r6 候选 `f2eac62d4d731c1f1ae4aba95191eb322bf8ecbd`；发布索引 `72705321685b4294d9128f626fff83f5ce572132` | annotated `v0.14.3` tag object `3aedbe34fc2725e5d4c7645883f918fca298b7a2` peeled 到 `72705321685b4294d9128f626fff83f5ce572132`；GitHub Release id `437560023`，非草稿/非预发布 | 2026-11-07 | 无新增数据库迁移；应用可回退 | r6 `scripts/check-local.sh`：19/19 gates exit 0；JUnit 467 tests、465 passed、2 skipped、0 failures/errors；前端 84 passed、Playwright 8 passed。证据 `artifacts/acceptance/0.14.3/final-gates-20261107-r6/{summary.tsv,backend-and-delivery.junit.xml}`。 | GitHub Release 三项远端摘要匹配本地：tar.gz `0a6108cfd5e98e8a924741ff61b1db2d2929f405b92d76704a81e245df3c4629`、manifest `4f4faf73f519c9c47a4accae33c713f8d4ed096886ff265a0863b6f7cf51f34a`、`SHA256SUMS` `40ecc63308d5975d3d861a3bf0e01660ef573d494ddb4499da39d0978567789e`。main Actions `42370364174`、tag Actions `42371981253`/`42372069677` 均在 runner 前因付款/消费限额阻断，0 steps。真实 AWS/MFA/CloudAccount 未完成，AWS 写入 0、测试实例 0 台、成本 USD 0。 | `v0.14.2` 或 revert 源码提交 `4cd7988844040a74c75157e5d03af66598aa094e`、`f2eac62d4d731c1f1ae4aba95191eb322bf8ecbd`；不反向迁移、不恢复 Token tombstone、凭据、安全事件或云状态 |
| 0.14.2 | SOCKS5 服务端流量计量、地区超额逐周期缩容回归 | 源码 `d6d6550ed76c9a5a560d7ddac04b592188450770`；缩容回归 `c48cddbba5bbef777590568029f49fa02c479dc9`；r5 证据 `2792ed95bff76cf3e5696d89c3c5e2d84a8c9dfb`；发布索引 `990b3f858725966465f4ccf19ce9a9310445a755` | `v0.14.2` annotated tag object `cdc2c18a1ea6e3392fb307690c1fed0aaf8f4275` peeled 到 `990b3f858725966465f4ccf19ce9a9310445a755`；GitHub Release id `437428455`，非草稿/非预发布 | 2026-11-07 | 无新增数据库迁移；复用现有 StatsService 用户计数和 epoch/sequence 幂等处理；应用可回退 | r5 干净源码提交 `c48cddb`：19/19 `scripts/check-local.sh` gates exit 0；JUnit 452 tests、450 passed、2 skipped、0 failures/errors；前端 84 passed、Playwright 8 passed。证据 `artifacts/acceptance/0.14.2/final-gates-20261107-r5/{summary.tsv,backend-and-delivery.junit.xml}`。 | GitHub Release 三项远端资产 digest 与本地一致：tar.gz `495aca7d78d28dacb10e290ea756a67e637b6edafc5b77359f9d484b92e9e371`、manifest `36914698febfe38690a5907ba33507c941997e411f75079e794b7a9c49af12df`、`SHA256SUMS` `ec64ee66c7a4af10fe232b17138ea02289df442b705532f5b313c814856f8589`。delivery-gates `42352685572`/`42353586340` 与 Release workflow `42353586370` 均 failure 且无 steps，根因未知，远端 CI blocked。AWS CLI identity 预检成功，但隔离应用尚未绑定 TOTP、CloudAccount 为 0；AWS 实机、SSH、动态 IP/健康读回及真实订阅/撤回未运行，未创建测试服务器，费用 USD 0。 | `v0.14.1` 或对源码/测试提交分别执行 `git revert d6d6550ed76c9a5a560d7ddac04b592188450770` / `git revert c48cddbba5bbef777590568029f49fa02c479dc9`；无反向迁移，不恢复 Token tombstone、凭据、安全事件或云状态 |
| 0.14.1 | IP 同步后订阅部分发布重试修复 | 源码提交 `78bbcf31b0230f6f8d9a09396ae5f8cd64229e19`；发布索引提交 `33d36785e76ae00dc83652ee7f6ace0e56c18c96` | `v0.14.1` annotated tag object `f20546a4a55c61753a9ae3562941765fd9335ad3`，peeled 到 `33d36785e76ae00dc83652ee7f6ace0e56c18c96`；GitHub Release id `437350564`，非草稿/非预发布 | 2026-11-07 | 无新增数据库迁移；应用可直接回退 | 干净源码提交 r2：19/19 `check-local.sh` gates exit 0；JUnit 450 tests、448 passed、2 skipped、0 failures/errors；前端 84 passed、Playwright 8 passed。证据 `artifacts/acceptance/0.14.1/final-gates-20261107-r2/{summary.tsv,backend-and-delivery.junit.xml}`。 | 三项 GitHub Release 资产的远端 SHA-256 与本地构建结果匹配。delivery-gates run `42341132257`、Release run `42341132078` 的 job `runner_id=0` 且无 steps，根因未知，远端 CI blocked。真实 AWS/SSH/订阅仍 blocked：当前控制密钥不能通过 AES-GCM 认证解封已绑定 credential version 1；测试库未绑定 TOTP，且无运行中的 X-ray 服务可经正常 MFA/Operation 流程恢复。未执行 AWS 写入、SSH、实例或订阅操作，费用 USD 0；Linux/systemd 实装测试跳过。 | `v0.14.0` 或对源码提交执行 `git revert 78bbcf31b0230f6f8d9a09396ae5f8cd64229e19`；不反向迁移、不恢复 Token tombstone、凭据、安全事件或云状态 |
| 0.14.0 | 地址池定时对齐、每日轮转重启、状态/IP/流量及订阅节点核对、bootstrap lease/fence、首次订阅发布和防火墙 fail-closed | 源码及 r10 候选 `c882ac03a29091825d4597b39bd753c3e70f7d18`；发布证据提交 `1c2a5ca78fbe809f4f5a21f7e6d6c358133d5b8d` | `v0.14.0` annotated tag 已推送，tag object `8ad91ccf12fe3aa1889fbb7ac8f91c02998fce01` peeled 到 `1c2a5ca78fbe809f4f5a21f7e6d6c358133d5b8d`；`v0.13.0` 历史标签不变 | 2026-11-07 | identity `0007_dailyrestartsuccesscursor` 新增 nullable 成功游标，为 additive migration；生产部署前由 migrator 应用 | r10 `scripts/check-local.sh` 在干净源码候选 `c882ac0` 上 19/19 gates exit 0；JUnit 449 tests、447 passed、2 skipped、0 failures/errors；前端 84 passed；Playwright 8 passed。证据为 `artifacts/acceptance/0.14.0/final-gates-20261107-r10/summary.tsv` 与 `backend-and-delivery.junit.xml`。每日轮转仅在自动重启 operation 最终 SUCCEEDED 后推进；失败保持成功游标，结果待对账时阻塞且不重放。续租在获取行锁并确认 fence 后开始计时 | 非草稿 GitHub Release 已创建且三项资产 SHA-256 与本地一致（tar.gz `3477c1196f49a5541e9a38e7222e9c3d7d572b57b5af51bb9e5c82da1673f96b`、manifest `8385076c5d4ef51f026ca483181fb7daa09a06b2dd1865952858e9118cba2554`、`SHA256SUMS` `24f0e06dc712347676ae1137c1706c2b3d3c612eea2d9d20ecb6984131f8acd2`）；自动 Release workflow 第 2 次尝试与 delivery-gates 第 2 次尝试均 failure 且没有 job steps，远端 CI blocked。真实 AWS/SSH/真实订阅未运行：绑定 credential version 1 无法解密，未做云写入，费用 USD 0；Lightsail/公网/设备/生产仍 blocked/not-run | `v0.13.0` 或对源码提交 `c882ac03a29091825d4597b39bd753c3e70f7d18` 执行 `git revert`；保留 `v0.14.0` tag/Release 作为审计历史；不反向迁移、不恢复 Token tombstone、凭据、安全事件或云状态 |
| 0.13.0 | 地址池自动对齐、每日轮转重启、状态/IP/流量同步与订阅节点对账 | `2544e21e29b79927d26ab940bfdd6e6f6ea0d197`（`b76d62f` 实现、`50d28a2` 资料、`2544e21` 最终验证）；旧候选 `4eaa45b4941f7d9a0a468ce01aead34c4600998d` 仅对应早期资料 | `v0.13.0` 已推送，peeled commit `2544e21e29b79927d26ab940bfdd6e6f6ea0d197`；GitHub Release 未创建 | 2026-11-06 | identity `0006_nodeautomationsetting`；单例配置表为 additive migration，生产部署前由 migrator 应用 | 最新本地 `check-local.sh` 的 19/19 gate exit 0；JUnit 419 tests、417 passed、2 skipped、0 failures、0 errors；前端 82 passed；隔离 E2E 数据库护栏 6 passed、Playwright 8 passed。GitHub delivery-gates run `42187129135` 与 Release run `42187198168` 均 `failure` 且无步骤执行；GitHub Release API 对 `v0.13.0` 返回 404、无远端资产。旧 55433 `xray_test` 清库事故仍为独立数据安全失败事件。 | 自动补池仍 fail-closed 到 `PROVISIONED`/`NEEDS_RECONCILIATION`，没有自动固定安装、可信 SSH 首次批准、防火墙读写、协议初始化、健康确认和首次订阅发布。每日重启按本地日最多排队一台，排队即记账，失败当天不自动重试。真实 AWS/SWAS、SSH、设备及生产仍 `blocked`/`not-run`；云成本 USD 0。 | `v0.12.2` 或对 `2544e21e29b79927d26ab940bfdd6e6f6ea0d197` 执行 `git revert`；不反向迁移、不恢复 Token tombstone、撤销凭据、安全事件或云状态；数据库不覆盖、不盲目恢复 |
| 0.0.0 | 基线 | `2da51e7` | `v0.0.0-baseline` | 2026-09-17 | 初始骨架 | `not-run` | `not-run` | `v0.0.0-baseline` |
| 0.0.1 | P0 | `2885503` | `v0.0.1` | 2026-09-17 | 无业务迁移 | runtime/skill/backend tests passed | `blocked` | `v0.0.0-baseline` |
| 0.1.0 | P1 | `fb0a2db` | `v0.1.0` | 2026-09-17 | identity 0001-0003 | 13 backend tests passed | `blocked` | `v0.0.1` |
| 0.2.0 | P2 | `851f8dd` | `v0.2.0` | 2026-09-17 | cloud_accounts 0001-0002 | 30 backend tests and static gates passed | `blocked` | `v0.1.0` |
| 0.3.0 | P3 | `f4975a7` | `v0.3.0-nodes` | 2026-09-17 | operations 0001; nodes 0001-0002 | 66 backend/installer tests, fixed Xray five-protocol runtime, Ruff, ShellCheck and static gates passed | real cloud/SSH/public probe `blocked` | `v0.2.0` |
| 0.4.0 | P4 | `aaf9913d4ed2eca5466c1b57f3c41f0228f029bd` | `v0.4.0-subscriptions` | 2026-09-17 | subscriptions 0001-0003 | 111 backend/installer/revocation tests; fixed parser, Xray, Ruff, ShellCheck, migration, boundary and secret gates passed | real cloud/SSH/public probe `blocked`; Shadowrocket device `not-run` | `v0.3.0-nodes` |
| 0.5.0 | P5 | `fd23a514a03ae50c3943c0bd6a890fe1533b623a` / `ee02808a50df0f1c4c1297b635ef95342c268cfa` / `de1ab0b1ff6c628415bb5b38ed6cd1133e880650` | `v0.5.0-console` | 2026-09-17 | 无新增业务迁移；test Cookie 名仅用于 HTTP E2E | 120 backend/installer/revocation tests; 11 frontend unit; 6 real-browser E2E; OpenAPI deterministic; typecheck/lint/build/Ruff/migration/boundary/secret gates passed | real cloud/SSH/public probe/production `blocked`; Shadowrocket device `not-run` | `v0.4.0-subscriptions` |
| 0.6.0 | P6/P6.3 | `69a6301` / `ad30634` / `e047495` / `c229c7fcf2574d3a024420da686b4abe4ef6ddc0` / `a5ff96e239c70b2b7c43d6c3e9f12bd96c588561` / `5cdeb704b80e2d0dab56efc2b6687f5ab6e720c7` / `353eb259f7b4aa4ebe7c762d0f8db698ab621ea0` / `6c8099d21462964237eb19e9b030faaa6cf9bf0c` / `924cd3d9741bc66bfee2cd72ec89752f3d0e2070` | `v0.6.0-delivery` | 2026-09-17 | subscriptions 0004；expand-only，无破坏性迁移 | 19 gates passed on source candidate `924cd3d...`; 181 backend/installer/deploy/recovery tests with 0 skipped; 11 frontend unit; 7 Chrome E2E; Compose/images/OpenAPI/Xray/formats/static gates passed at `2026-09-17T19:59:55+08:00` | real cloud/SSH/public probe/production `blocked`; device/CI `not-run`; deletion/IP release `risky_not_executed` | `v0.5.0-console` |
| 0.7.0 | Release/installer/hot-update | `2c021ba25cb1c819948a9528617759b93b21f15d` / `8f7f21d752d3db39580bac40625f1bdd72597e84` | `v0.7.0` | 2026-10-29 | 无新增数据库迁移；版本元数据与 OpenAPI 同步 | 安装器/发布包 `5 passed, 1 skipped`; 前端单测 `40 passed`; typecheck/build/boundary/acceptance validator passed; GitHub Release 已手动创建并上传 3 个资产；自动 workflow 因账户计费阻断 | GitHub tag/release passed；匿名 raw bootstrap 因仓库 private 返回 404；real production image switch, SSH and public browser acceptance `not-run` | `v0.6.0-delivery` |
| 0.8.0 | Console redesign/release | `7a93596775a7da1ec08126e6c4e691c3c66b50e3` | `v0.8.0` | 2026-10-30 | 无新增数据库迁移；前后端/OpenAPI 版本元数据同步 | 前端单测 `46 passed`（15s timeout）；typecheck/lint/build passed；installer/deploy `35 passed, 5 skipped`；release package/checksums, uv lock, boundary, acceptance validator and diff passed；secret scan exit 1 with 2 historical ledger findings | GitHub tag/Release and 3 asset digests passed; Actions blocked before runner startup by account billing; private-repo anonymous bootstrap returned HTTP 404; production image switch, cloud, SSH and device acceptance `not-run` | `v0.7.0` |
| 0.9.0 | 单 IP 地址池/服务器管理与 AWS 地址对账发布 | `583df4f739184b8af85737deacec93d3f75f624a` | `v0.9.0` | 2026-10-31 | nodes `0005_single_internal_ip_pool`、`0006_enforce_single_pool_and_remove_pause`；expand/contract 兼容迁移，未应用到生产数据库 | 后端 `316 passed, 7 skipped`；前端 `65 passed`；typecheck/lint/build、Chrome E2E `7 passed`、OpenAPI/TypeScript 双生成、安装器 `13 passed, 3 skipped`、发布包/SHA-256、uv lock、迁移、boundary、acceptance 和 diff passed；secret scan exit 1 with 2 historical ledger findings | GitHub annotated tag and non-draft Release verified; all three asset SHA-256 values match locally built assets; Actions blocked before runner allocation (`runner_id=0`, no steps); real AWS/SWAS, SSH, public probe, device and production switch `not-run` | `v0.8.0` or `git revert 38a183b5d9a10b1d2e783049f49ab890f61a7bc5` |
| 0.10.0 | 门禁可见化与前端控制发布 | `33b1e3ea61a56ebed218acd49ade8066d3264178` | `v0.10.0` | 2026-10-31 | identity `0004_provideridentitynetworksetting`；expand-only，数据库覆盖配置可回退应用但不反向迁移生产 | 后端 `329 passed, 7 skipped`；前端 `71 passed`；typecheck/lint/build、OpenAPI/TypeScript 双生成、安装器 `3 passed, 1 skipped`、uv lock、迁移、boundary、acceptance、diff、secret scan passed；本轮改动范围 Ruff passed，仓库既有未修改文件仍有 22 项 Ruff 命中 | GitHub annotated tag and non-draft Release verified; Actions run `41183083183` failed before runner allocation (`runner_id` absent, 0 steps); three asset SHA-256 values match locally; real AWS/SWAS, SSH, public probe, device and production switch `not-run` | `v0.9.0` or `git revert 33b1e3ea61a56ebed218acd49ade8066d3264178`; do not reverse security state, credentials, Token tombstones or cloud state |
| 0.11.0 | 单订阅池与订阅管理简化发布 | `a0527d6de3e1485a95a158becfaa0e34a109e45e` | `v0.11.0` | 2026-11-02 | subscriptions `0006_subscriptionpool_and_subscription_pool`、nodes `0007_region_quota_zero`；expand/contract 兼容迁移；0006 已应用到专用本地库，0007 保留待部署前应用 | 订阅后端聚焦 `36 passed`；前端订阅/交付 `7 passed`；vue-tsc、定向 ESLint、OpenAPI/TypeScript 确定性、边界、验收矩阵、diff passed；完整订阅套件清洁专用库此前 `84 passed`，本次共享库复跑 `67 passed, 17 failed`，失败为测试库占用/残留和缺失 SecurityState | GitHub annotated tag `v0.11.0` 的 peeled commit 与正式非草稿 Release 已核对；远端 `SHA256SUMS`、manifest、tar.gz 摘要分别为 `14853de2e00820830084ef808421de70f5b581f745f6657bc905835157934eb2`、`f84284e6ef22e820b3ffaf91b3cdcc34f10fc12484c08ae9bced6621186fadf0`、`20a2e91662e7330514bbbd46a81ad46558580cbd6f6b4bf97b569232c293b6af`，远端校验文件验证通过；真实 AWS/SWAS、SSH、公网探测、设备、生产 TLS、生产切换和完整浏览器 E2E `not-run`；生产发布保持 `blocked` | `v0.10.0` 或对发布提交执行 `git revert`；不反向迁移、不恢复 Token tombstone、撤销凭据、安全事件或云操作结果 |
| 0.12.0 | 状态同步、AWS 地区目录与中文管理界面发布 | `7694984795f5a501b3f390aa9648dd7ef3d18087` | `v0.12.0` | 2026-11-02 | identity `0005_nodestatussyncsetting`；兼容新增单例设置表；生产发布前由 migrator 应用 | 后端聚焦 26 passed；前端串行 78 passed；typecheck/lint/build、Django check、迁移漂移、OpenAPI/TypeScript 确定性、安装器 3 passed/1 skipped、边界、验收、diff passed；Ruff 未运行（本地环境缺少可执行文件） | GitHub Release workflow 成功；delivery-gates run `41421735958` 在冻结依赖安装阶段因 catalog mismatch 失败，后续门禁未运行；远端 `SHA256SUMS`、manifest、tar.gz 资产摘要为 `9d2fea262771ad906c5290036f46b8fc5682c4b2f8c89ea58d3e36b587a15d22`、`050f6bc96b68246e972ffb33d6bbbace3ba93ffec12d62248798fd38da162758`、`4693e42af1fa776c1e68f306c7c0f8898ef81ddab2124d57a3259611a0c0aa8e`，远端校验通过；真实 AWS/SWAS、SSH、公网探测、设备和生产切换 `not-run`；生产发布保持 `blocked` | `v0.11.0` 或对发布提交执行 `git revert 7694984795f5a501b3f390aa9648dd7ef3d18087`；不反向迁移、不恢复 Token tombstone、撤销凭据、安全事件或云端状态 |
| 0.12.1 | v0.12.0 功能发布的 pnpm 冻结锁文件一致性修订 | `9f1a10782c2b0c88163e83d83753c4ad271d9511` | `v0.12.1` | 2026-11-02 | 仅修正 `@tanstack/vue-store` catalog 锁定值；不新增数据库迁移 | CI 模式冻结安装通过；本地后端 21 passed、前端 78 passed、安装器 3 passed/1 skipped；delivery-gates run `41423915567` 在 Ruff 阶段失败，发现 25 项诊断，后续门禁未运行 | Release workflow run `41423911493` 成功；正式非草稿 Release 三项资产远端 SHA-256：`6581e6b77d8189d723dab17e47276d3616b1e277a0f5eaff62a525516e0496dd`、`bf85f8bce1ab9270db874d0518eb6d2e1da8137464074cd726f65540084022fe`、`73bd4d15776dccebdab1695f5a9c3031dced8bf65fa3a7314dec16fba268506`；真实 AWS/SWAS、SSH、公网探测、设备和生产切换 `not-run`，生产发布 `blocked` | `v0.12.0` 或 `git revert 9f1a10782c2b0c88163e83d83753c4ad271d9511`；不反向迁移、不恢复 Token tombstone、撤销凭据、安全事件或云端状态 |
| 0.12.2 | v0.12.1 全仓库 Ruff 门禁修复与订阅撤销中文标签回归 | `pending` | `v0.12.2` | 2026-11-02 | 无新增数据库迁移；仅 Python lint 风格清理、前端断言和版本元数据 | Ruff 0.13.1 `backend tests` passed；前端聚焦展示测试 5 passed；完整 delivery-gates、安装器和发布包检查待发布 | GitHub Release/CI/资产读回待完成；真实 AWS/SWAS、SSH、公网探测、设备和生产切换 `not-run`，生产发布保持 `blocked` | `v0.12.1` 或对发布提交执行 `git revert`；不反向迁移、不恢复 Token tombstone、撤销凭据、安全事件或云端状态 |

2026-11-13 后续审计提交 `fb18b17ac8ec6af2d5ef2101640c80f813c7efdb` 的 Delivery Gates：run `43288393181` / job `131427792836` completed/success；artifact `13976388205`，3,058,304 bytes，digest `sha256:5fa932f50b84f9f0f3f61c89f313158a80fb02d0c4ab8c5e053909c8c1e59b53`。该结果只验证文档回执提交，真实 AWS/生产验收仍 blocked/not-run。

2026-11-13 审计回执提交 `6ab1496ef4b463922456c85cdde22b07365660e6` 的 Delivery Gates：run `43284986716` / job `131415886469` completed/success，返回的全部步骤成功；artifact `13974618516`，3,014,874 bytes，digest `sha256:ee53687fdca89506b4d230568deac68734d055fd319514e4ca4044f1e0ca5e89`，有效至 `2026-11-26T19:08:51Z`。该结果验证审计提交，不改变 AWS/生产验收仍 blocked/not-run 的结论。

P3 锁文件摘要：`backend/uv.lock` 为 `903eb25ec192a4181cff7e950b5e2fba11095fb76c2abcb44ae832b4c3e1e114`；`installer/manifest.json` 为 `2ed19fe494e91d0ece94c7d13c6851f5e55a14c817a401050ec12149f65a24bc`。固定 Xray 发行物缺失或摘要不匹配时安装门禁失败，不回退到在线 `latest`。

P4 锁文件摘要：`backend/uv.lock` 为 `0d84b8c84a81685b99b029ea809285c32b368fff3a1bcff4e2b8fcc3ab050696`；`installer/manifest.json` 为 `2ed19fe494e91d0ece94c7d13c6851f5e55a14c817a401050ec12149f65a24bc`；固定订阅解析 Compose 为 `bc3b1c67fd9f634eed7b905b64f787a432b46ff226c1c1e408a52b9254500bb0`。恢复或应用回退不得删除 Token tombstone、安全事件、已撤销凭据或云操作结果。

P5 锁文件摘要：`backend/uv.lock` 为 `0d84b8c84a81685b99b029ea809285c32b368fff3a1bcff4e2b8fcc3ab050696`；`frontend/pnpm-lock.yaml` 为 `1407eea1cf3de6cc8cdf711b15985f3ccce5399252eedda1dd9036ce433a048a`；`installer/manifest.json` 为 `2ed19fe494e91d0ece94c7d13c6851f5e55a14c817a401050ec12149f65a24bc`。Vben 固定上游和许可证见 `frontend/UPSTREAM.md`；浏览器证据见 `artifacts/acceptance/0.5.0/`。应用回退不得恢复已撤销 Token、凭据、云操作结果或安全屏障状态。

P6 锁文件摘要：`backend/uv.lock` 为 `247c08482f6f2c8193ff6e915c8a3a01ccab4b76a617e339559375c13a4c33e1`；`frontend/pnpm-lock.yaml` 为 `1407eea1cf3de6cc8cdf711b15985f3ccce5399252eedda1dd9036ce433a048a`；`installer/manifest.json` 为 `2ed19fe494e91d0ece94c7d13c6851f5e55a14c817a401050ec12149f65a24bc`。OpenAPI 与生成 TypeScript 摘要分别为 `8eb8ecc3eb7c3ef0ffeb6eb8666581c8ef29b8e1aa6bba223ad25a2653573940` 和 `ef497b2eca58ef59b02c6b36105af4e2a0eeeabd74927c25b476338cfc59bead`。

P6 本地镜像 ID：backend `sha256:c219bc15b6abbe24e40be12aec723d63c5b3183e74bb62c53ddd7e46190f75c9`、frontend `sha256:5a3c117ba9bfc53452be1d9fc7b309b122e29488810850bd5ce13d69d8d75b6f`、backup-tools `sha256:12c06b2a52040b3c634f160c52837ce3752849a610560750e62d4b1ce570fe7b`。完整清单见 `artifacts/acceptance/0.6.0/image-manifest.json`；这些是本机镜像 ID，不是 production registry 摘要。加密恢复测量见 `artifacts/acceptance/0.6.0/recovery-measurement.json`，本轮测试耗时 2.043s。

从 P6 回退应用时使用 `v0.5.0-console` 或对 P6 提交执行 `git revert`，并保持 subscriptions 0004 与安全账本向前兼容。不得回滚或删除 Token tombstone、撤销记录、云操作结果、已失效凭据或恢复安全屏障；从备份恢复必须进入新隔离目标并保持 `MAINTENANCE`，完成审计/撤销追平及全量凭据轮换后才能人工复开。

## 回退规则

1. 应用版本回退使用阶段标签或 `git revert <commit>`，不使用强制推送和硬重置。
2. 数据库只允许向前兼容迁移；回退应用不能恢复已撤销 Token、凭据或云资源状态。
3. 生产发布回退只切换已验证镜像；若迁移不可逆，先进入维护模式并执行对应恢复演练。
4. 恢复环境默认 `MAINTENANCE`，订阅返回 503，worker 禁止云写，直到审计追平和凭据轮换完成。


## 2026-12-12 新版本序列 v0.0.2

云账号可以离线保存，名称及凭据可留空。待验证记录可以单独验证或补充凭据，身份核验通过后可启用。[PR #8](https://github.com/shiyi-log/X-ray/pull/8)

合并提交为 `c6a136a19724380484b4c4a810d9ad48e27e174f`。附注标签对象为 `0c4bba332ef5014c1d75b4128a9ef9946f9d163a`，已向 GitHub 发布并验证安装器、清单和 `SHA256SUMS` 的公开下载字节。主分支源码 CI 及验证命令见进度与台账。[正式发布](https://github.com/shiyi-log/X-ray/releases/tag/v0.0.2) · [源码 CI](https://github.com/shiyi-log/X-ray/actions/runs/48960365880)

新增 `cloud_accounts.0003_allow_unverified_accounts`，已在一次性 SQLite 验证旧账号及凭据版本保留。实际运行环境迁移和部署尚未执行。回退参考 `v0.0.1`，保留当前数据库架构、审计和云状态。


## 2026-12-12 新版本序列 v0.0.3

订阅集中到一个池，创建后直接发布。创建模板移入订阅管理配置，支持预设下拉。服务器表简化地区与目标台数编辑，修复 SQLite 自动缩容的归属查询。云账号支持分次保存待验证凭据。本机 Docker 升级执行器随源码提供。 [PR #9](https://github.com/shiyi-log/X-ray/pull/9)

合并提交为 `5200781c4fdf36a61b2397a1f090813f1df0e386`，附注标签对象为 `7a08c22a8a612c14f6c6760e5ebcebb7563bf8f6`。GitHub 于 21:56:45（UTC+08）发布并设为最新版。安装器、发布清单和 `SHA256SUMS` 的公开下载与本地字节一致。安装器 SHA-256 为 `c172dbb8f80622a8bf606aa3883e17af3adea6a936288e71f7bccd950bc48988`。 [正式发布](https://github.com/shiyi-log/X-ray/releases/tag/v0.0.3) · [主分支源码 CI](https://github.com/shiyi-log/X-ray/actions/runs/48982228499)

本版无新增数据库迁移。交付范围为 GitHub 源码与安装器。应用回退参考 v0.0.2，源码回退保留数据库架构、审计与云状态。


## 2026-12-13 生产切换到 v0.0.3

生产 X-ray 从 0.0.1 升级到 0.0.3。发版源码是 `5200781c4fdf36a61b2397a1f090813f1df0e386`，于 00:44:30（UTC+08）完成。加密备份通过 SHA-256 校验，`cloud_accounts.0003_allow_unverified_accounts` 已应用。管理及订阅入口健康，后台 worker 已应答。生产库的云账号、受管节点和活动订阅数量与上线前一致。 [管理台](https://admin.xray.ai163.cc/) · [订阅健康检查](https://sub.xray.ai163.cc/health/live)

应用回退使用原 0.0.1 不可变镜像和该次发布保存的配置，保留已迁移数据和安全历史。

## 2026-12-13 · v0.0.4 版本范围与回退

本版改进服务器创建、执行异常后的对账、每日重启、订阅恢复和管理列表，详见 [更新说明](../CHANGELOG.md) 和 [PR #10](https://github.com/shiyi-log/X-ray/pull/10)。交付范围为 GitHub 源码和静态安装器，实际发布状态以 [GitHub 发行页](https://github.com/shiyi-log/X-ray/releases) 为准。

本版没有新增数据库迁移。升级前请核对配额和创建开关，来源不明且尚无写入迹象的旧任务仍可能创建付费实例。应用回退可参考 v0.0.3，保留数据、审计和云操作状态。

## v0.0.7 · 2026-12-13 · 服务器列表与总览同步

- 基于 v0.0.6 的修复 3c26774，排除已删除记录并在返回服务器管理和服务器表时刷新。无新增迁移。应用回退点为 v0.0.6 的验证镜像、受信任快照与原配置。
- PR #13 的缓存页刷新已覆盖 11 台实例分页、数据减少以及请求未结束时多次切回的测试。发布状态以 GitHub Release 为准，升级证据以实际回读为准。

## v0.0.8 · 2026-12-13 · 后台投递、隔离任务与就绪检查

- 基于 cf53408。投递命令常驻运行，自动核对已删除节点的过期隔离，订阅服务就绪检查仅依赖数据库。应用回退点为 v0.0.7，保留已记录的审计及任务终态。无新增数据库迁移。

## 2026-12-13 v0.0.9

- `release-prod-009` 基于 fbb8535，简化订阅名称，增加周期服务复核、停机撤下及恢复发布。无新增迁移。应用回退点为 v0.0.8，保留操作和审计历史。

## 2026-12-13 v0.0.10

- `release-prod-010` 基于 37261bd，各地区统一补机模板，保留独立配额和创建前复核。无新增迁移。回退点 v0.0.9，注意旧版地区模板兼容要求。

## 2026-12-14 v0.0.11

- `regional-bundles-1214` Lightsail 自动补机核对同规格地区套餐及价格，支持显式单笔失败对账，模板字段不变，无新增迁移。回退到 v0.0.10 前先停用数量对齐，保留操作及云端状态。

- `regional-fill-1214` 北京时间 2026-12-14 01:58:17 发行 v0.0.11，#17 合并 ec9b38827afd65d32fbd66ec7ecb951f7407722e，02:01:39 完成升级。三附件及线上镜像校验通过。

## 2026-12-14 v0.0.12

- 修正地区流量差异和主动变更为低价模板后的单笔对账，处理升级时过期 JS 的加载问题。无新迁移，回退保留已提交的云操作。

## 2026-12-14 v0.0.13

- Google 定时连通性检查与 IPv4 故障恢复。已启用状态同步的生产站点升级后会启用自动重启。独立保留每日轮换。新增 nodes.0010 和 worker 双栈网络。回退前先关闭状态同步并核清在途操作，保留数据、订阅与审计。

- [PR #19](https://github.com/shiyi-log/X-ray/pull/19) 已合并为 d11a6d7006763f079523af88e62f1e49b3ee624c，北京时间 2026-12-14 16:51:43 发布 [v0.0.13](https://github.com/shiyi-log/X-ray/releases/tag/v0.0.13)。3 个资产回下载与 SHA-256 一致。16:59:35 完成生产升级，已核对备份、nodes.0010、10 个服务、双栈 worker 和公网静态资源。未执行恢复演练或主动停机测试。

## 2026-12-15 v0.0.14

- IPv4 第三轮确认失败、整机撤下成功后直接提交停机，确认已停止后直接提交开机。独立于每日轮换。回退至 v0.0.13 前核对在途操作，保留已发生的云端变更，无数据库结构变化。

- [PR #20](https://github.com/shiyi-log/X-ray/pull/20) 合并提交 606017aedaf802a5a197cd68a4c478a210f21902。[v0.0.14](https://github.com/shiyi-log/X-ray/releases/tag/v0.0.14) 于北京时间 2026-12-15 17:14:18 正式发布，3 项附件复核一致。17:23:10 生产从 0.0.13 升到 0.0.14，备份复核通过，未应用迁移。17:24 首轮定时双栈检查 6/6 通过，两个订阅均与节点一致。未主动制造故障或换 IP。

## 2026-12-16 · v0.0.15

- 从 606017a 发布稳定性、山西单点拨测与日限额、即时换址、Lightsail 回显请求支持。新增 identity.0008、nodes.0011，兼容旧版写入。升级须备份，核对 Worker 密钥挂载、在途任务、订阅与防火墙回读，旧镜像可保留新列回退。具体启用及回退见订阅说明。

## v0.0.16

- 修正 0.0.15 实际 TCP 回执和山西单点 IPv4 调度。相对 76da5db 无新迁移，沿用既有预算和故障锁。

- [PR #21](https://github.com/shiyi-log/X-ray/pull/21) 合入 76da5db，v0.0.15 于 2026-12-16 23:15:48 发布并于 23:19:01 升级完成。两个迁移与备份通过。
- [PR #22](https://github.com/shiyi-log/X-ray/pull/22) 合入 43171fea3856131b65155310810d960df2c8d42b，[v0.0.16](https://github.com/shiyi-log/X-ray/releases/tag/v0.0.16) 于北京时间 2026-12-17 00:37:14 发布，00:39:56 升级完成，沿用两项迁移。旧版镜像和备份保留，回退前必须先处理在途停启。

## v0.0.17

- 换址后在当前新 IPv4 的宝塔和 Google 及本轮应用核验通过后恢复订阅。无新迁移。回退到 0.0.16 前须考虑旧版会提前重新发布。

- [PR #23](https://github.com/shiyi-log/X-ray/pull/23) 合并到 6f73f449aa04c16773e8dd1fcdeac5174c932ef8。[v0.0.17](https://github.com/shiyi-log/X-ray/releases/tag/v0.0.17) 于北京时间 2026-12-17 01:54:24 正式发布。01:56:54 升级完成，备份通过，无新增迁移。

## v0.0.18

- 生产停用每日固定换址。上次已确认换出的动态 IPv4，在间隔后仍明确连接失败时可以按新轮次重试。保留健康节点及待复验门禁。每日用量默认统计不设上限，显式正数仍生效。无新增迁移。

- [PR #24](https://github.com/shiyi-log/X-ray/pull/24) 合并到 ae3f3ff07b0e12908ca5fd2e26bf30ff4f61449d。[正式版 v0.0.18](https://github.com/shiyi-log/X-ray/releases/tag/v0.0.18) 北京时间 2026-12-17 05:09:40 发布，05:12:14 生产升级完成。上一版回退须恢复正数限额配置，并将 `XRAY_BT_DAILY_LIMIT` 切回原正数值，避免旧版将 0 解释为完全禁用。


## 2026-12-18 v0.0.19 文档版本

- [PR #25](https://github.com/shiyi-log/X-ray/pull/25) 通过独立项目审查、PR Python/Vue CI 和 `PR Agent - Review`（`NEUTRAL`），合并提交为 `d1962d681eae2ff961cde60c822c6ea252ffb8ad`。主线 CI run `50181068205` 成功。
- annotated 标签 `v0.0.19` 的 tag object 为 `cb30ed42c3c098e6d0a218fdc07456402bed5038`，peeled 到合并提交。GitHub Release `v0.0.19` 已正式发布，非草稿、非预发布。安装器归档、manifest、`SHA256SUMS` 均已回下载核对，归档 SHA-256 为 `935ff28cd5739afe5e2b9ab21ffed1fab0cb9ef539062c5e913f71090b947970`，manifest SHA-256 为 `7fa5083462410db8315ada4dcd25c920c1af30f900a0c2e6bf1cb2b004e3f958`。manifest 中的版本、标签和提交与本次发布一致，归档不含被忽略的 `__pycache__` 或 `.pyc`。
- 本版仅包含验收/运维/管理员恢复历史记录、版本元数据和安装器标签同步，无应用代码、数据库迁移、云资源或生产部署变更。源码回退使用 `v0.0.18` 或对本轮提交执行 `git revert`，不恢复数据库、凭据、安全事件或云状态。

## 2026-12-26T14:33:07+08:00 · v0.0.20 发布回执与 v0.0.21 候选

- [v0.0.20](https://github.com/shiyi-log/X-ray/releases/tag/v0.0.20) 已正式发布，附注标签指向 `ce22d1d63bdb3dd36376335fe865557ef676ad67`。该提交的前端检查首轮超时。组织 [PR #5](https://github.com/shiyi-work/X-ray/pull/5) 和 [PR #6](https://github.com/shiyi-work/X-ray/pull/6) 合入后，[源码检查 50714580032](https://github.com/shiyi-work/X-ray/actions/runs/50714580032) 通过，覆盖 `4680cf06b734c3687e3d382f50e354c1b876c77e`。保留原标签与早期记录。
- v0.0.21 以该组织主线为基准，包含测试、CI、审计摘要和版本元数据。无新增 API 或迁移。验收矩阵只更新文档版本和生成时间，历史验证范围不变。安装器固定 `v0.0.21`，正式发布前仍须通过组织合并提交的源码检查并核验附件。候选门禁见 `docs/progress.md`，最终提交以附注标签及发布清单为准。
- 回退点为 `v0.0.20`。保留已有迁移及撤销记录。生产升级、数据库恢复和客户端验收另行执行。

## 2026-12-26T17:33:24+08:00 · v0.0.22 订阅状态与源码验证修复

- 基准为 v0.0.21 的 `1ca782b73ccacc37bc53899f652eadf65e0e3eed`。首次交付仍只显示一次，活动链接可重读。已撤销的单条链接返回 409 和 `SUBSCRIPTION_LINK_INACTIVE`，仍活动但不可恢复的历史链接保留原错误。节点数相同但就绪与发布集合不同也会提示待同步。
- 不新增迁移、依赖或 API 路径。安装器默认标签为 `v0.0.22`。验证记录见 `docs/progress.md`，实际提交以正式附注标签指向和安装器清单为准。回退点为 v0.0.21，保留既有订阅、撤销记录、数据库和安全历史。GitHub 源码发布不执行生产部署。

## 2026-12-29T21:19:24+08:00 · v0.0.23 主线同步与发布预检

- 版本 PR 基于组织主线 `5a7d33ddbc8208a987f94c07ce241acd2cdbd95c`。同步安装器默认标签、应用版本元数据和变更记录。仅更新验收矩阵的版本与生成时间，不改变既有结论。
- 门禁记录见 [进度](progress.md)。正式发布须核对组织合并提交及主线 CI，最终提交以附注标签 `v0.0.23` 和安装器发布清单共同确认。无新增依赖、迁移或应用行为变化。
- 回退点为 [v0.0.22](https://github.com/shiyi-work/X-ray/releases/tag/v0.0.22) 的 `043186ddd05846c6fcf7dff3fbd3693661ada374`。保留历史标签和已发布附件。生产部署、数据恢复和真实客户端验收独立进行。
