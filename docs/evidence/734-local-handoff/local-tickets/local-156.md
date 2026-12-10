# local-156 · 数据清理：去掉多版本后的冗余，以及数据卷将满

- 标签：`needs-triage`
- 状态：待分拣。2026-12-08 凌晨维护者定下 ADR 0020（时点只按业务时间，不做多版本）后提出要清理策略。体积是 ZCode 当夜只读量出来的；下面每一步删除都要维护者授权，目前什么都没删。第 1 步的只读调查当晚已做完，结果见「第 1 步查到了什么」。**2026-12-09 晚复测：数据卷只剩 2.3 GiB，约 42 小时少了约 5 GB，等维护者定先清哪一步。同晚 21:00–21:30 按维护者「清理无用分支、备份、临时文件」的要求做了 F 类（仓库内外的 worktree、缓存、临时文件，不含 `data/`），可用空间 4.0 → 18 GiB，另停掉一个残留的 launchd 任务（写出过 5.2 GB）；回执见「2026-12-09 晚清理回执」。**2026-12-10 早又做了一轮（随合并与切换正式环境到 main 一起），可用空间 21 → 22 GiB，回执见「2026-12-10 早清理回执」。`data/` 内的各步仍等授权**。2026-12-10 上午过决策时问过维护者（先出只读清单还是等今晚夜链按新规则重发之后再说），未作答，维持不动。**2026-12-10 傍晚又做一轮（随「push 远程，清理无用分支、备份和临时文件」），只清了十几 MB；排练库归档随后按维护者的「删吧」删除（940 MB），新查出的 9 月分支恢复包保留，回执见「2026-12-10 傍晚清理回执」**
- 负责人：未认领
- 父票：无
- 关联：ADR 0020、[local-152](local-152.md)（规则与实施）、[local-012](local-012.md)（留存 lifecycle）、[ADR 0019](../../../../adr/0019-data-availability-by-use.md) 第五条（按引用和可恢复性退役旧版）
- Blocked by：无。第 3、4 步原等 local-152 上线，2026-12-10 07:51 正式环境已切到含它的 main（[local-165](local-165.md) 上线回执）
- 创建：2026-12-08 · 更新：2026-12-10
- GitHub 同步：未同步；URL：无

## Problem Statement

**先说要紧的：数据卷快满了。** 2026-12-08 02:50 量得：卷 228 GB，已用 171 GB，剩 8.1 GB。仓库目录占 39 GB，其余约 130 GB 在 Ditto 之外。

**2026-12-09 20:25 复测：只剩 2.3 GiB（99%），约 42 小时少了约 5 GB，照这个速度一两天内会写满。** 同一晚只读对了构成：Ditto 这边几乎没涨——`data/` 共 26 GB，大五项里只有 `data/canonical` 从 4.1 GB 涨到 4.8 GB（每晚发布加对象），`metadata`、`provider_payloads`、`source_observations` 和 `.cache` 与 12-08 一样；仓库目录之外，`/System/Volumes/Update` 占 15 GB（系统暂存的 macOS 更新，卷上有 `com.apple.os.update-*` 快照），推测是这几天少掉的空间的主要去处，没有逐项证实。当晚 21:55 的夜链在这个余量上照常跑。ZCode 当时只清了自己的东西：12-07 与当天运行遗留的 pytest 临时目录（约 0.6 GB），以及只为一条测试改动建的 worktree `.worktrees/ci-harness-web-graph`（`du` 显示 1.7 GB，实际只多出约 0.5 GiB——uv 装的包是 APFS 克隆，和缓存共享块，所以 worktree 的 `du` 数字不能当可回收空间）。清完剩 3.2 GiB。

| 位置 | 体积 | 说明 |
| --- | --- | --- |
| `data/metadata` | 9.6 GB | 几乎全是 `metadata.sqlite` |
| `data/provider_payloads` | 7.1 GB | 供应商回执的留存载荷，Tushare 占 7.0 GB |
| `data/source_observations` | 5.8 GB | `objects` 5.3 GB（50,248 个 JSON）、`observations` 487 MB |
| `data/canonical` | 4.1 GB | 发布对象 943 个共 3.7 GB；版本清单 73 份共 381 MB |
| `.cache` | 5.3 GB | 仓库内的缓存 |
| 其余 `data/` | 约 2.2 GB | capital 928 MB、market 487 MB、operations 368 MB、fundamental 286 MB、strategy-artifacts 273 MB、logs 138 MB、trading 70 MB |
| `.worktrees`、`.venv`、`node_modules` | 3.5 GB | 各分支的环境 |

**大头在哪。**

- 留存载荷按数据集：`fina_indicator` 3.0 GB，`moneyflow` 770 MB，`fund_portfolio` 619 MB，`valuation_metrics` 525 MB，`stock_daily` 366 MB。`fina_indicator` 在 10 月分五批取回（已发布行的取得日期是 10-06、10-11、10-12、10-24、10-27）。
- 元数据库按表（含索引）：`valuation_metrics` 约 3.8 GB，`fund_report_evidence` 1.6 GB，`etf_reference_observation` 约 1.8 GB，`margin_trading` 约 1.0 GB。

**去掉多版本之后哪些是冗余。**

| 类 | 内容 | 体积 | 现在能不能删 |
| --- | --- | --- | --- |
| A | 不再被读的版本数据：发布包里的 `adj_factor_versions`、同一公告下的财报多版 | 很小。因子版本每个版本 9.6 MB，原始载荷在 `adj_factor` 的 137 MB 里 | 等 local-152 上线 |
| B | 同一段历史被重复取回的留存载荷 | `fina_indicator` 3.0 GB 是最明显的 | 等 local-152 上线 |
| C | 旧发布版本和它们的对象 | 73 份清单 381 MB，加上只有旧版本引用的对象 | 能，需授权 |
| D | 没有任何清单引用的孤儿清单和对象 | 没量 | 能，需授权，现有命令先列后删 |
| E | `source_observations` 5.8 GB、`metadata.sqlite` 里 `valuation_metrics` 和 `etf_reference_observation` 的大表 | 约 9 GB | 构成已查清，见下。估值表约一半是重复的那一代，能删，需授权；另两块要先定留存口径 |
| F | `.cache` 5.3 GB、已合并分支的 worktree | 约 5 GB 起 | 缓存能删；worktree 按合并后的清理约定 |

按体积看，多版本本身不是占空间的大头。大头是重复取回的载荷（B）和两块构成不明的东西（E）。

## What to build

ZCode 建议的顺序，先查后删，每一步单独授权。

1. **先查 E。** 只读。已做完，见「第 1 步查到了什么」。
2. **D 和 C。** 用现有的 `data-products canonical-orphans` 先列后删。旧版本只留最近若干份加当前基线，其余按 ADR 0019 第五条退役。先定留几份。
3. **local-152 上线后做 B。** 同一数据集、同一段时间只留最后一次取回的载荷。删之前先用准备保留的载荷在临时目录重建一次发布，和现行发布逐项一致才删。
4. **随后做 A。** 停止发布 `adj_factor_versions`，随 C 一起清掉。
5. **F。** 清 `.cache`；已合并分支的 worktree 按约定当次清理。

不动的：用户账本（Paper、手工账户）、要保留的运行报告、当前基线和它的恢复证据、每条记录最新值的唯一来源。

## 第 1 步查到了什么（2026-12-08 凌晨，ZCode，只读）

**`source_observations`（5.8 GB）是供应商原始回应的留存。** `objects/` 里 50,248 个 JSON，每个是一次请求的原始回应（`content`、`source_sha256`、`source_acquired_at`），按内容哈希平铺；`observations/` 里 118,962 条记录，每条写明来源、接口、请求参数和指向的对象，487 MB。118,962 条记录里有 68,714 条指向已经存过的对象。所以它和 `provider_payloads` 确实是同一批取数的两种存法：这里是原始回应，`provider_payloads` 是归一化以后的行。按对象计的大小：

| 接口 | 对象数 | 记录数 | 体积 |
| --- | --- | --- | --- |
| Tushare `fund_portfolio` | 4,435 | 6,792 | 1.31 GB |
| Tushare `daily_basic` | 1,946 | 2,960 | 0.95 GB |
| Tushare `adj_factor` | 4,886 | 10,014 | 0.47 GB |
| Tushare `fina_indicator_vip` | 59 | 249 | 0.37 GB |
| 上交所 `published_etf_share_census` | 7,706 | 8,064 | 0.29 GB |
| Tushare `fund_daily` | 4,077 | 13,676 | 0.28 GB |
| 三张财报的 `*_vip` | 1,360 | 3,354 | 0.63 GB |
| 其余接口 | 25,779 | 73,853 | 1.25 GB |
| 合计 | 50,248 | 118,962 | 5.55 GB |

`fund_portfolio` 是最大的一块：6,792 次请求，平均每次近 200 KB，取的是基金定期报告的持仓。

**`valuation_metrics`（3.8 GB）每个证券日存了两版。** 24,878,153 行，12,512,397 个证券日：

| 每个证券日的行数 | 证券日数 | 行数 |
| --- | --- | --- |
| 1 | 151,332 | 151,332 |
| 2 | 12,356,374 | 24,712,748 |
| 3 | 4,691 | 14,073 |

全部行的 `effective_to` 都是空的，也就是两版都算现行有效，读取时再按取得时间挑。两版的来由没有逐行核，按时间推断是 2026 年 10 月的回补和 11 月 26 日的全量重取（local-097）。只留一版的话表少一半，约 1.9 GB，要重整数据库才能真正腾出来。

**`etf_reference_observation`（1.8 GB）九成是 ETF 的收盘价。** 3,723,865 行里 `price_close` 占 3,306,467 行：1,875 只 ETF，从 2012-01-04 到 2026-12-07 每个交易日一行，按字符串存；按行数比例估约 1.6 GB。其余是名称、上市日、交易所等字段各 6 万行上下，分布在 2026-10-03 以后的 33 个观察日。收盘价在 `etf_daily` 里另有一份。

**`fund_report_evidence`（1.6 GB）是 958 份基金定期报告的原文。** 736 个代码，平均每份 1.7 MB，以二进制存在库里，合计约 1.7 GB。

**这对清理顺序的影响。** 能直接量出收益的是两处：估值表去重约 1.9 GB，`price_close` 这份重复的收盘价约 1.6 GB。前者是数据迁移，要等 ADR 0020 的规则定了哪一版算最新，再授权做。后者要先回答一个问题：按日的 ETF 参考观察值还有谁在读，读的是不是只有价格以外的字段。原始回应那 5.3 GB 删起来最需要先定口径，因为它是重新推导发布包的唯一依据。

## 2026-12-09 晚清理回执（ZCode：worktree、缓存与临时文件，不含 `data/`）

维护者当晚要求「清理下无用分支、备份、临时文件」。`data/` 内的 A–E 五步没有动，仍按上面的顺序等授权。清理前后正式 Web、API、Prefect 都是 200，两个 launchd 任务没动。数据卷可用空间从 4.0 GiB 升到 18 GiB。

**查到一个残留的 launchd 任务在持续写盘。** `org.ditto.local112.observe-first-window` 是 11-30 用 `launchctl submit` 提交的，没有 plist 文件，所以 `~/Library/LaunchAgents` 里看不到。launchd 对这种提交的任务是退出即重拉，脚本自己的终止条件（12-01 10:20 之后跳出循环）在每次重拉时都立即成立，于是每次只追加一行就退出，约 12 秒一轮，到 12-09 共运行 59,393 次。每轮都访问正式 API 的 `/api/v1/status` 与 `close-readiness`（后期全部超时）。累计写出 `ditto-local-112/.cache/local-112-live/first-window-events.jsonl` 5.23 GB，其中设计内的首窗口证据（11-30 21:41 到 12-01 10:19）只有 12.1 MB、143 行。21:04 卸载任务；保留这 143 行，同目录的 `first-window-events.trim-note.json` 记了原体积与原因。末期每分钟只涨几 KB（两次采样约 8 KB/分钟），所以它不是「42 小时少 5 GB」的来源，那 5 GB 的去处仍以上面的推测为准、未逐项证实。

| 做了什么 | 数量 | 实际多出的空间 |
| --- | --- | --- |
| 残留观察任务卸载，证据文件瘦身 | 1 个任务；5.23 GB → 12.1 MB | 约 5.2 GB |
| 已进 `main` 的游离 worktree | 16 个（见下） | 约 6 GiB |
| 切换演练留下的隔离规范库副本 | 13 个目录加 1 个目录库 | 约 0.7 GB |
| 旧 Web 构建与一份 Prefect 库备份 | 26 份 `formal-dist`、`prefect-before.sqlite` | 约 0.2 GB |
| 临时目录与 `/tmp` 残留 | 见下 | 约 0.6 GB |
| 进废纸篓（清空才释放） | 3 项 | 约 25 MB |

这四项合计约 12.7 GB，其余约 1.3 GB 是同时段另一会话的验证结束自己释放的。

**worktree。** 移除 `ditto-local-107`、`ditto-local-107-etf-valuation-live`、`ditto-local-112`、`ditto-local-130`、`ditto-local-130-adj-factor-pit`、`ditto-local-135`、`ditto-local-130-etf-nav`、三个旧发布检出（`031dc7b97`、`3690d85f`、`550084af`）和 `.cache/workstation-releases/` 下六个。判定依据：都是游离 HEAD、是 `main` 的祖先、没有未提交改动、没有进程或端口占用。保留 `ditto-release-f054562fe`（正式环境在用）和 `.worktrees/local-165-display-latest`（在途）。分支没有可删的：本地 `main` 加两条在途分支（`codex/local-165-display-latest` 领先 6 个提交、`fix/ci-harness-web-graph` 领先 1 个），远端只有 `main`，stash 为空。

**证据去向。** 前五个 worktree 的 `.cache/` 里有 150 个被票面和记忆引用的文件，整体挪到 `.cache/cleanup-20261209/worktrees/<原目录名>/.cache/`（同卷重命名），新旧路径对照在同目录上一级的 `relocated-paths.json`。8 份文档里的 166 处引用已改写到新位置：local-107、112、119、121、130 票和三份研究文档。其中 6 份是已入库文件，现在是未提交状态，只改了路径。`/Users/chevy/Desktop/code/ditto-local-107-repair-live/` 不是 worktree，是早先只留下证据的目录，有 30 处引用，保留。

**隔离规范库副本。** 在 `ditto-local-130-adj-factor-pit` 的 `.cache` 里，是 12-05 切换演练用的 `workstation-combined-*`、`workstation-standard-republish-*`、`workstation-activation-order-*`、`financial-indicator-canonical`、`candidate-canonical`、`canonical-2026`，以及 `market-consumer-run/artifact-catalog.sqlite`（86 MB）。这些目录内部没有任何引用。对象多数是指向别处的硬链接（删除集合内的 inode 合计 2.94 GiB，另有 3.34 GiB 与集合外共享），所以只多出约 0.7 GB。同目录的脚本、日志和结论文件都留着。

**旧构建与备份。** `.cache/local-123-production/` 下 23 个旧切换目录的 `formal-dist`（`f054562fe` 的在用，没动）、`.cache/2026-12-02-workstation/` 下 3 份，以及 12-02 切换前的 `prefect-before.sqlite`（37 MB）。各目录的 `cutover.json` 等小文件保留，其中三份被引用。还删了别名软链接 `ditto-local-122`。

**进废纸篓。** `~/.Trash/ditto-cleanup-20261209/` 里有 `.cache/local-112-production/`（11-30 到 12-02 那一代切换的脚本与日志，观察任务停掉后已无人写）、`api-production.log`（12 MB）和 `web-production.log`。

**临时目录。** `<TMPDIR>` 从 50,324 个条目降到 6,636 个，`ditto*` 从约 43,680 个降到 0，删掉的是 `runtime.py:155` 泄漏的空目录（泄漏点没修）和两个只剩符号链接的排练目录壳。`/private/tmp` 下删了 12-07、12-08 做引擎对照时的探针目录（`ditto-144-*`、`ditto-147-*`、`ditto-152`、`ditto-157`，约 600 MB）、12-03 的 25 张界面截图和十来个被系统清空后留下的目录壳。`/tmp/ditto-149` 被票面引用，保留；当天的 PR 草稿与日志没动。`~/.codex/worktrees/` 下 8 个只剩标记文件的空壳目录和 5 个空目录已删。`data/` 里没有 `.tmp` 残片，没有遗落进程。

**没动的，等维护者定。**

1. `.cache/local-107-evidence/cleanup-20261203/metadata.sqlite.xz`（940 MB）：12-03 清理时把一份排练态 `metadata.sqlite`（5.4 GB）压成的归档，带回执和 sha256。
2. 四个证据区：`.cache/local-107-evidence` 1.9 GB（含上一项）、`.cache/cleanup-20261209/worktrees/` 1.4 GB、`.cache/local-130` 1.0 GB、`.cache/local-123-production` 0.4 GB。都有票面引用，按被引用的证据保留。
3. `ditto-beta-cache`、`ditto-beta-config`、`ditto-beta-state`（共 37 MB）和 `~/.local/state/ditto`（3.8 MB，11-15 一次 API 以它为状态根运行时建出的目录）：11-28 已交裁决，仍未定。
4. `pytest-of-chevy` 里的旧运行目录：与别的项目共用，没动。当天的 `pytest-783`（435 MB）与 `pytest-784`（96 MB）属于另一会话的验证。
5. 废纸篓里的 `ditto-cleanup-*`：清空废纸篓才释放空间。

**下次注意。** `launchctl submit` 提交的任务没有 plist 文件，删文件不会卸载它；排查用 `launchctl list` 和 `launchctl print gui/$(id -u)/<label>`，卸载用 `launchctl remove <label>`。一次性的观察脚本要么在到达终点后不再写文件，要么改用带 `StartCalendarInterval` 的 plist。

## 2026-12-10 早清理回执（ZCode：随「合并、切 main、清理」一起做，不含 `data/`）

维护者当早要求「删除无用分支、备份，临时文件」。清理前后正式 Web、API、Prefect 都正常；其间正式环境切到了 main `7f221adc9`（[local-165](local-165.md) 上线回执）。数据卷可用空间 21 GiB → 22 GiB。`data/` 内的 A–E 五步仍然没动。

| 做了什么 | 数量 | 说明 |
| --- | --- | --- |
| 已合并的 worktree 与分支 | 1 个 worktree；本地 3 条、远端 3 条 | `.worktrees/local-165-display-latest`（②③的分支）；#13、#15、#14 的远端分支随合并删除。本地与远端都只剩 `main` |
| 旧发布检出 | 1 个（`ditto-release-f054562fe`） | 切换后核对无进程、没有 `.cache` 证据才移除 |
| 旧 Web 构建与旧切换备份 | 1 份 `formal-dist`、9 份 `prefect-before.sqlite` | 12-03 至 12-08 各次切换的 Prefect 库备份（每份 37.5 MB）。各目录的 `cutover.json`、plist 备份、日志保留；本次切换的备份 `7f221adc9/prefect-before.sqlite` 保留 |
| 废纸篓 | `~/.Trash/ditto-cleanup-20261209/`（23 MB） | 12-09 移入的三项，已清空 |
| 游离状态根 | `ditto-beta-cache`、`ditto-beta-config`、`ditto-beta-state`（共 37 MB）、`~/.local/state/ditto`（3.8 MB） | 9–11 月早期试验留下的。仓库代码与脚本没有引用、没有进程打开；11-28 起等裁决，这次按「删除无用」处理了 |
| 测试临时目录 | `<TMPDIR>` 下 `ditto*` 2,001 个（全是空目录） | `runtime.py:155` 的泄漏没修，跑一轮阶梯就再长回来 |
| `/private/tmp` | 18 个脚本与草稿、1 个评审探针目录 | 无引用的都删了。保留 `/tmp/ditto-149`（票面引用）和 12-09 的 CI 日志（`ditto-osv-job.log`、`ditto-shard7-job.log`、`ditto-web-job.log`、`ditto-pr11-*.log`，共约 4.6 MB，[local-167](local-167.md) 还要用） |

没动的，仍等维护者定：`.cache/local-107-evidence/cleanup-20261203/metadata.sqlite.xz`（940 MB，带 sha256 回执的排练库归档，按证据保留）；四个证据区要不要瘦身；`pytest-of-chevy`（与别的项目共用）。`data/backups/` 是空的，没有可删的。

**这轮查出的两处流程问题：**

- 切换脚本依赖的 `cohort.py` 在 12-09 被挪进归档后，launchd 看门狗一旦重启就起不来。12-09 21:30 到 12-10 07:30 之间正式环境一直处于这种状态，只是看门狗没有重启过才没出事。已改成脚本自带环境生成，并与运行中进程的环境逐键核对一致。**挪走或清理被忽略目录里的文件之前，要先查有没有运行中的东西在用它们**——12-09 只查了票面和记忆里的引用。
- `task verify-push` 在游离的发布检出上是空跑却报成功（[local-169](local-169.md)）。

## 2026-12-10 傍晚清理回执（ZCode：随「push 远程，清理无用分支、备份和临时文件」一起做，不含 `data/`）

维护者当天傍晚在 #16、#17、#18 合并之后提出。清理前后正式 Web、API、Prefect 都是 200。数据卷可用空间清理前后都是 31 GiB，这一轮只有十几 MB，大项前两轮已经清过。`data/` 内的 A–E 五步仍然没动。

| 做了什么 | 数量 | 说明 |
| --- | --- | --- |
| 待推送与分支 | 无 | 本地 `main` 与 `origin/main` 一致（`20097d69d`），没有 stash；本地、远端都只剩 `main`。远端有一个归档标签 `archive/ditto-app-filtered-main-20260904`，不是分支，没动 |
| 泄漏的测试临时目录 | `<TMPDIR>` 下 `ditto*` 220 个，全是空目录 | `runtime.py:155` 的泄漏没修 |
| `/private/tmp` | 3 个评审探针目录、1 个空目录、8 份日志，约 5.5 MB | `cr-local-157`、`local-157-review`、`local-143-review-probe` 是票已合并的评审残稿，`ditto-501` 是空目录。日志是 12-09 的 CI 日志（`ditto-pr11-*`、`ditto-osv-job.log`、`ditto-shard7-job.log`、`ditto-web-job.log`；local-167 的修复已合并，用不上了）和 `ditto-local165-pit.log`。保留 `/tmp/ditto-149`（票面引用） |
| 旧切换备份 | 3 份，约 6.9 MB | `.cache/2026-12-02-workstation/198b90f54/prefect-before.sqlite.gz`（12-02 的 Prefect 库备份）、`.cache/local-123-production/canonical-before.sqlite`（12-03）、`4d2a1f9fa/canonical-before-standard-publish.sqlite`（12-05），都没有引用。当前切换的 `7f221adc9/prefect-before.sqlite` 是正式环境的回滚点，保留 |

没动的，等维护者定：

1. `.cache/local-107-evidence/cleanup-20261203/metadata.sqlite.xz`（940 MB）：带 sha256 回执的排练库归档，前两轮都按证据保留。**已删。** ZCode 报告时给的是三个选项（只删归档、都删、都留），推荐只删归档；维护者 2026-12-10 傍晚回「删吧」，ZCode 按推荐的「只删归档」执行。删前核对了 sha256 与回执一致（`23ff054e…`），没有进程打开它。可用空间 31 → 32 GiB。回执 `metadata-archive-receipt.json` 留作记录；同目录的 `trading.sqlite.gz`（8.5 MB）是账本库的归档，没动。
2. **本轮新查出**：`.git/cleanup-backups/20260909-221553/merged-branches.bundle`（95 MB）和同目录的 `completed.json`。9 月 9 日清理分支时留的恢复包，装着 8 条已删除分支（PR #96、#109、#110、#124 至 #128、#137）的原始提交尖端，内容以压缩合并的形式在 `main` 上。2026-12-10 核对：这 8 个尖端在本地对象库里没有，远端广播的引用里也没有指向它们的，恢复包是仅存的一份。记录只在 `.cache/2026-12-02-workstation/50e05306f/cleanup-backups.json` 里，票面与记忆此前都没提过。维护者那次只回了「删吧」，按「只删归档」处理，恢复包保留。
3. 四个证据区要不要瘦身、`pytest-of-chevy`（与别的项目共用）：同前两轮。
4. `~/.codex/worktrees/map11-r8-hud`：空目录，不是 Ditto 的 worktree，没动。

## 验收

- 每一步删之前有清单和体积，删之后数据卷剩余空间对得上。
- 当前基线能通过读回；十年回测在清理后的库上仍能跑完。
- 留存规则写进现有的 lifecycle 配置，不另起一套。

## 关联记录

- 来由：维护者 12 月 8 日凌晨「数据集梳理优先，并且还有数据清理策略，现在数据这样优化完很多无用冗余」。
- 量体积的命令都是 `du` 和 `dbstat`，只读。
