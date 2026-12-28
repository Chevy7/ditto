# local-233 候选交接

## 接收顺序

1. 主持人只向首次接触者发送[问题单](participant.md)和分配好的匿名单帧。[答案及分配顺序](moderator.md)和[首答记录](first-look.csv)分开保管。开场先记录原话、视线和依据，允许操作后再记录改变。
2. 非实施者先单独领取[走查单](observer.md)。交第一轮原始观察后再打开[逐页对照](pages.md)和评分要求。测试与视觉意见分别归档，不把实施者判断替作独立证据。
3. 集成人核对本页和[原票](../../tasks/tickets/local-233.md)的提交、契约与证据目录，执行隔离恢复。日用只在[父票](../../tasks/tickets/local-227.md)记录。[跟跑与恢复表](follow-up.md)列明当前可做的步骤与需要另行授权的操作。
4. 原始回执写到独立目录，记录账户、计划或实验版本、业务时钟、数据代际、操作、预期和实际差异、修复后重测。正式账户和参与者的原话仅保存在授权环境，不入库。

## 判定边界

设计稿用于对照视觉和任务用意。原题与日用样本若证券、日期、份额或来源不同，分别记录。实屏截取自隔离工作站，不是正式账户的收益证据。浏览器、单元及接口结果均不能替代五位新参与者的首答。

## 候选与恢复

本轮可核对的版本是 M8 的送审提交。压合后核对 Git 文件树。两次提交的编号分别保留，Web 与 API 运行身份均取送审提交。M9 只改文档。下表的 SHA-256 以本机证据根 `.cache/local-233/` 为准。打包时保留的锁文件摘要、工具版本和 153 份 Web 文件摘要见 `m9/identity-cand6/identity.json`。

| 对象 | 标识或 SHA-256 |
| --- | --- |
| Web 与 API · 0.1.0 · v1 · testing | `119045df07a2af6a659cd2de599265eb775aad27` |
| 文件树 | `eb9aacacb90e633b18ca654c8319da88b1e65f2c` |
| `contracts/openapi/v1.json` | `3f2d04de12ead497535fd60171e2992b0398dd83cd08700c3b3cc9d3effb60ad` |
| `m9/identity-cand6/candidate-src.tar.gz` | `5a92cc937dff208426a9ef299d420358a215db79484df4ffb223302975f661d8` |
| `m9/identity-cand6/web-dist.tar.gz` | `06d75c17e713553cb6ff118380709272b3b1ea6ca8580145bda9ae66aa152855` |
| `m9/restore-cand6/` 内唯一全备 | `659c7714d0a3342992980ebefe9c6b7b94b9f8fd7336d5428207f5e4cbab5263` |

隔离输入为 N3 合成工作站，API 通过 FastAPI TestClient 读取。`/api/v1/system/status` 的版本、提交、契约版本及摘要逐项与 Web 元数据比较。保留身份字段后再比较，健康探针另看。源码和 Web 压缩包是本次可复建输入。本机 Docker 入口不可用，未验容器镜像、正式安装包、常驻进程和真实账户。若按合并后提交出包，必须用同一提交重新构建两端并复核身份。

1. 在隔离目录建样本，读取基线后用 `ditto ops backup-workstation --profile full --include-artifacts` 执行全备。湖文件另行冷拷到 `lake/`，不在三库全备包内。早期演练未带校验文件被拒，保留失败原件。正式记录使用档案及同名 `.sha256`。移开原数据，确认旧路径不可读，在另一空目录用 `ditto ops restore-workstation` 还原，再补回湖文件。
2. 比较工作站 52 表、参考 7 表、目录 6 表。逐一比较 12 份策略回测产物、18 份湖文件与 1 个附件。恢复及重启差异列表均为空。保留实际目录记录、脚本、校验值、分段日志与 `report.json`。
3. 恢复后再开独立进程，重读同一测试实例的净值、基准、报告、账本、计划、研究草稿和系统身份，七项均相同。第八项 `/healthz` 仅时间戳变化。完整演练 23.532 秒，其中备份 2.164 秒、恢复 2.091 秒。仅为小型样本测时，不外推到正式数据规模。
4. 试排时一次临时调度触发上游请求并超时，进程已结束。其后在隔离副本关闭调度重做，原日志保留。正式跟跑要另验自然调度、入库、次日可用、故障处置与恢复，见[跟跑表](follow-up.md)。

## 证据位置与复核顺序

- 从 [76 项核对表](verification.md) 找题号。取 `m9/handoff3/claims.tsv` 的编号、候选、输入、读数、对照及分组，再取 `evidence.tsv` 的文件、字节数和 SHA-256。分组包含同题的相邻输入，按日期、账户、时相、证券、研究版本及计划筛选。直接请求与下载原件以各批 `evidence/` 为准，复跑命令见[原票](../../tasks/tickets/local-233.md#further-notes)。失败版和试排分目录保留。
- 看画面时先用 `frames.tsv` 分开基础路由与原题，查首帧、稳定帧、测量与设计输入。`type.tsv` 汇总含补充态的各帧，`roles.tsv` 是逐项位置和字阶，`scroll.tsv` 保留内容区及长列表的分母，`geometry.tsv` 记录选股和持仓首行。图价关系见 M8 的 `evidence/v15-visual-craft/plan-*`。只读 134 份设计文件的对应关系与摘要见 `source.tsv`。
- `m9/b-cand6/` 保留 B 原题 12 月盘中链，`r06-cand6` 保留 562920.SH 三入口，`pool-cand6` 保留 11 只自选池及两种重开，`threshold-cand6-{below,boundary,above}` 分存门槛两侧与等值。各目录的原始运行日志与回执独立保管。
- 主持人单独保管 `m9/handoff3/moderator-only.tsv`，按编号从 `first-look/` 一次只发一张图。15 个分配位不计作 15 次答题。打包交给参与者时只含当次题面和单帧。独立复评另见[观察记录](reassessment.md)。
- 本机目录不进 Git。原始资料留在授权工作站，移交异机前先验证路径及摘要。M9 当时未定位上一轮复评压缩包，后续补核如下。

## 旧版复评归档补核

2026-12-27 制定 [local-236](../../tasks/tickets/local-236.md) 时，在本机 Codex 的 12 月 24 日工作站评审目录找到 `ditto-v15-040062d10-review.zip`。压缩包 56,890,893 字节，SHA-256 为 `815d8d923cb39de679d4d1599e6a9c8a2926889a4b5f95d32a7b7dfd74d5aceb`。CRC 全过，313 个成员的名称、内容摘要与解压目录逐项一致。元数据记录的制品为 `040062d10b1355b6443a2a49dc5ca5fe9451da66`，契约摘要与该提交的 OpenAPI 文件一致。

清单含 146 张正式只读或隔离截图、78 张前版留图、84 张 V15 设计示例和 5 份报告材料。M9 索引中 82 张 V15 设计输入均与同名示例逐字节相同，另两张是双主题倒挂示例。旧评 34 项、12 题、72.80/100 和 23/40 可追溯。原归档可用于核对同一情境的画面，不说明所有状态同输入，也不能证明完整操作、真实耗时或正式安装包身份。保留 M9 复评的原始范围及得分。

## 分批合入与可恢复记录

| 批次 | PR | 实际基线 | 已验提交 | 主干压合 | 本机证据目录 |
| --- | --- | --- | --- | --- | --- |
| M1 | [#171](https://github.com/Chevy7/ditto/pull/171) | `d1eafb24c` | `153cbbcf9` | `51d3df094` | `m1/153cbbcf9-verified/` |
| M3 | [#172](https://github.com/Chevy7/ditto/pull/172) | `51d3df094` | `c92cba9ce` | `3f06447f9` | `m3/c92cba9ce-verified/` |
| M2 | [#173](https://github.com/Chevy7/ditto/pull/173) | `3f06447f9` | `8194f90d8` | `0d35ce6af` | `m2/8194f90d8-verified/` |
| M4 | [#174](https://github.com/Chevy7/ditto/pull/174) | `0d35ce6af` | `82ed27388` | `fa6ee2750` | `m4/82ed27388-verified/` |
| M5 | [#175](https://github.com/Chevy7/ditto/pull/175) | `fa6ee2750` | `1f33d8bb8` | `acac74f4e` | `m5/1f33d8bb8-verified/` |
| M6 | [#176](https://github.com/Chevy7/ditto/pull/176) | `acac74f4e` | `2f6bcbabf` | `5f11054d2` | `m6/2f6bcbabf-verified/` |
| M7 | [#177](https://github.com/Chevy7/ditto/pull/177) | `5f11054d2` | `c410c1efb` | `3a78de593` | `m7/c410c1efb-verified/` |
| M8 | [#178](https://github.com/Chevy7/ditto/pull/178) | `3a78de593` | `119045df0` | `92e681aac` | `m8/119045df0-verified/` |

按合入顺序列示。各目录的 `proof-index.json` 列完整提交号、文件树、契约、九组系统测试及附件摘要。逐批核过主干父提交和送审文件树，保留 `pr-head.bundle` 与验证记录。M9 交接只动文档。
