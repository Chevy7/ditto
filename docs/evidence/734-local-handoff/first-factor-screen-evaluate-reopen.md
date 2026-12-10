# 20 日动量从新筛选到新评价的实测

2026-12-06，北京时间。用正式筛选器保存了一次纯 A 股动量 Top 20。随后用相同发布程序和相同规范数据，在隔离状态根新建动量工件及评价。独立 HTTP 会话重开两份结果，隔离 API 进程重启后再次取得相同评价。选股与评价是否使用同一信号、已选名单是否有可计量的未来收益，分别在 12 月 4 日和 11 月 20 日两个截面核对。

**裁决。** 12 月 4 日共同可计算的 5,572 只证券，物化原始动量转成同池分数秩后，与筛选器逐券完全相等；正式 Top 20 连顺序也一致。该日的 5 日标签仍未成熟。11 月 20 日另外冻结的研究名单有成熟标签，验证了固定一批证券后跟踪其收益的算法。普通评价接口以因子及其物化版本为输入，未接受筛选运行号。产品目前能保存、重开和比较因子信号，尚不能把某次正式筛选的 20 个标的直接作为评价样本。[正式筛选](http://127.0.0.1:5173/markets/screener?spec=factor-acceptance-momentum-1m-20261206&run=selection-run%3Asha256%3Ad5309d68e67fd9a4edd783520111ed52f21fa0556f7493de2c4a4044ae9167e9) · [筛选 HTTP 读回](http://127.0.0.1:18059/api/v1/selections/runs/selection-run%3Asha256%3Ad5309d68e67fd9a4edd783520111ed52f21fa0556f7493de2c4a4044ae9167e9) · [本次新评价详情的本机副本](../../../data/research/first-factor-screen-evaluate-reopen/eval-reopened.json.gz)

## 正常入口与输入

| 项目 | 实测值 |
| --- | --- |
| 发布身份 | 正式与隔离 API 均为 `3690d85fca1ebfc540bb2d71fabce7747c7a83f1`，契约 `4b8321bf84061118a946d89622dd87af43dc0fdf3bf3b8171e3f684281758929` |
| 固定数据 | `csi_a_share`，规范版本 `c260e043ce6773adc47682a1ce770cfa906f9c4ef38e9cda903b0ddd8683656d`，发布信息截止为北京时间 12 月 5 日 11:31:30.497453。清单披露历史重建及适用范围 |
| 新筛选 | 18:54 从正式 `POST /api/v1/selections/runs:assembled` 获取真实输入，HTTP 200。正式 `POST /api/v1/selections/runs` 沿用原回显的三项时钟，18:55:27 返回 201。此次创建耗时 15.418 秒 |
| 筛选参数 | `factor-acceptance-momentum-1m-20261206` v1；股票，`momentum_1m` 权重 1、Top 20、最小平均成交额门槛 0、最小上市天数 1、显式空涨跌停排除列表、回看参数 60 天、随机种子 0，无其他因子条件 |
| 筛选时点 | 日期 12 月 4 日北京时间 15:00，知识和发布查询截止同为 12 月 6 日 18:54:30.623657。该入口在当前工作站时钟读取最近完整会话，原始行情实际窗口为 10 月 8 日至 12 月 4 日 |
| 新工件 | 隔离状态根执行正式 `ops factor-materialize`，固定上述数据版本、`momentum_1m` v2、full、11 月 2 日至 12 月 4 日，产生 `drv-e57c5070a1ce`，25 个行情日期、139,337 行 |
| 新评价 | 隔离 API 原有评价为 0。向 `POST /api/v1/research/factors/momentum_1m/evaluation-runs` 提交 v2、上述日期、股票、后复权、持有 5 会话、5 分位、20 日滚动窗，成本注释 0；数据集标签 `stock_daily`，股票池标签 `csi_a_share`。18:59:16 返回 201，耗时 1.221 秒 |
| 保存身份 | 筛选 `selection-run:sha256:d5309d68e67fd9a4edd783520111ed52f21fa0556f7493de2c4a4044ae9167e9`。评价 `factor-evaluation:sha256:ac6c191b8f56375b7c150188292094abb2d219e956343307c90677a904bbfbdd` |

正式库原有动量工件引用 11 月 27 日的 `61b9f67e…` 规范版本。筛选器选择的工作站版本已推进到 12 月 4 日。为保持两端身份一致，新评价由独立目录中的 SQLite 和新因子工件承载；规范版本和数据对象读取本机正式归档。两个入口的相同版本由筛选回显的 `membership_version`、工件发布清单、评价实际 `input_identity` 三方校核。研究 API 的 `catalog_snapshot_id` 与 `universe` 是人工标签，不作为此项证明。[筛选原始入参](../../../data/research/first-factor-screen-evaluate-reopen/screen-save-request.json) · [新工件回执](../../../data/research/first-factor-screen-evaluate-reopen/mat.stdout) · [评价原始入参](../../../data/research/first-factor-screen-evaluate-reopen/eval-request.json) · [创建响应](../../../data/research/first-factor-screen-evaluate-reopen/eval-create.json.gz)

## 当日信号与成熟样本

**12 月 4 日的真实筛选。** 筛选请求含 5,581 只，5,572 只有有限分数秩，最终选入 20 只。5,561 条排除分别为低于 Top 20 的 5,370 条、ST 的 182 条、缺数据的 5 条、资格不符的 4 条。整次状态为 `degraded`，行业轮动子快照因缺行业输入为 `blocked`。本次只用了价格动量。物化工件同一行情日期有 5,573 个有限值，其中有 1 条 `1003744 / 689009.SH / 九号公司-WD`。规范清单将该存托凭证排除于纯 A 股池，保留底层报价；筛选名册中也没有该证券。按共同 5,572 个 ID 将后复权 20 段价格动量转为平均秩除以样本数，逐只分数差最大值为 0，Spearman 为 1，前 20 的证券顺序与正式保存完全一致。对第一个日期先取交集再排名，可以避免池外一条报价改变全池分数。[逐券核对脚本](../../../data/research/first-factor-screen-evaluate-reopen/compare.py) · [核对结果及名单](../../../data/research/first-factor-screen-evaluate-reopen/screen-materialized-check.json)

**评价的决策日分母。** 11 月 2 日至 12 月 4 日累计应有 139,476 个证券日，133,734 个候选行，133,555 个有效因子值，105,634 个可定价标签。记录缺行 5,742、空值 179、未成熟 27,848、已到期未定价 73。19 个有数值的日度 Rank IC 均值 −0.127917。12 月 4 日决策截面有 5,581 个合格成员、5,575 行候选、5,569 个有效值，全部 5,569 个标签待成熟。行情日期或晚于当日收盘到件的值，须按可知时间对齐到合格决策截面。因而当天行情原值与筛选一致，也不能推导当天选出的 20 只有已实现的 5 日收益。[评价完整详情](../../../data/research/first-factor-screen-evaluate-reopen/eval-reopened.json.gz) · [时间对齐与标签](../../../packages/application/src/ditto_application/queries/forward_return_service.py)

**11 月 20 日成熟截面。** 从同一新工件按生产评价的可知时间和成员资格对齐后，得到 5,579 个合格成员、5,572 行候选、5,566 个有限动量值。先按动量降序、证券 ID 升序取 20 只并固定名单，随后才读取 11 月 27 日的标签。第 20 与 21 名的原始动量差为 0.02528，无并列边界。全截面 5,563 只有价，3 只不可交易/定价；20 只全部有价。20 只等权的五日后复权收盘到收盘毛收益为 +15.6738%，全体有价成员等权为 +5.6516%；把全部 5,563 个证券对重算 Rank IC 得 −0.3159001637401486，与保存评价该日逐值相等。最高五分位毛收益 +4.1168%，最低五分位 +8.8023%。当日最强 20 只和整个最高五分位的结果可以方向不同。历史检查只使用因子有限值作为该次 Top 20 的选择条件，未套用 12 月日用筛选的 ST 和交易资格过滤，也未走账户成交；仅用于验收名单冻结、未来标签和评价读回。它是当前固定发布上的历史重建。[固定名单及逐券五日收益](../../../data/research/first-factor-screen-evaluate-reopen/matched-20261120.json) · [先排序后读取标签的检查](../../../data/research/first-factor-screen-evaluate-reopen/matched.py)

**分组次序确实改变了该日结果。** 已部署实现对未来收益做内连接后才划分五组。我们保持同一工件、同一决策日和同一计价规则，只将定组提前至读取标签之前。未来缺价的 3 只证券保留在事前组分母，另外 1 只有价证券的组别因此改变。事前最高组 1,113 只，其中 1,112 只有标签，平均毛收益 +4.108213%；最低组 1,114 只，其中 1,113 只有标签。先定组的 Q5−Q1 为 **−4.694051%**，归档值为 **−4.685416%**，相差 **0.86355 个基点**。Rank IC 的共同有价样本比较和独立固定的 Top 20 没有使用该五分位划组结果。这是单日实测，偏差的方向和大小不能外推。[生产分组运算](../../../packages/features/src/ditto_features/evaluation/metrics/portfolio.py#L59) · [两种分组与逐组分母](../../../data/research/first-factor-screen-evaluate-reopen/matched-20261120.json)

## 从正式筛选一键跟踪

本次新评价留在隔离目录。正式评价服务取已物化的治理工件，正式库当时只有 11 月 27 日版本的动量。直接在正式评价页改写「股票池」或「快照」标签，无法让它改用新筛选的 12 月 4 日输入。正式筛选已可在工作台「市场 → 筛选器」按规格 `factor-acceptance-momentum-1m-20261206` 重开，也可使用文首直达链接。本次新评价的离线原件和正常 API 重开方式列在下节。

最小产品改动是在已保存筛选旁增加「跟踪这次入选」，向已有评价流程传递可核对的筛选运行号、固定名单及决策时可知的因子值，核验实际规范数据和持有期。保存时固化入选分母与排名，缺当期工件时明确告知；到期前显示「5 个交易会话尚未到期」，到期后逐券补入同口径标签，保留缺价项并显示已定价数。跟踪这份名单与评价全市场因子的结果各自保存，详情可回到原筛选。这个最小切片不需要改变日用筛选引擎或引入参数扫描。

## 独立会话重开和复核

19:00:17 以新进程、新 HTTP 客户端按运行号重开正式筛选、隔离评价列表及详情，三者均为 HTTP 200。筛选创建和详情全字段一致，其中 `15:00+08:00` 与 `07:00Z` 按同一时刻比较；评价列表及详情包含的创建摘要均与原回执一致。关闭隔离 API 后重新启动，再用新的客户端于 19:01:48 验证相同结果。两次评价详情 HTTP 响应 SHA-256 均为 `df7fea3bf2d10d4135707d52309a3a84ed688f59dc86c470b8de69810e685998`。原始 HTTP 返回及两次重开的校验值均已留存。[两次重开回执](../../../data/research/first-factor-screen-evaluate-reopen/http-reopen.jsonl)

19:06 用全新 Chromium 会话复核两个工作台页面。正式筛选深链从正式 API 读出这次运行，显示 12 月 4 日 15:00、入选 20、排除 5,561、状态 `DEGRADED`；第 1 名卡莱特 1.0000、第 20 名联合化学 0.9966。评价页面使用正式前端，仅在此次浏览器会话将读取转发至隔离真实 API。页面按已存运行号打开 11 月 2 日至 12 月 4 日的评价，显示五日、五组、24 个评估日、19 个已到期、Rank IC 均值 −0.1279，11 月 20 日为 5,563 个有效配对／5,572 个候选。普通访问该评价页面连接正式库。浏览器没有创建新的评价。

用户可直接打开上方正式筛选链接。隔离评价及计算输入保存在仓库 `data/research/first-factor-screen-evaluate-reopen/`；详情压缩包脱离服务也可读。移入这个长期研究目录后，又从其中启动隔离 API，按同一运行号读取 HTTP 200，整份详情 SHA-256 与上文一致，随后关闭该进程。该目录约 8.3 MiB，持久化时保留 `state/metadata`、`state/derived`、`state/canonical`、原始响应与复核脚本。行情对象及版本清单沿用既有只读用途链接，未复制正式数据库。隔离 API 完成复核后已关闭。需要重新打开同一隔离评价时，在本机仓库根目录执行下列命令，另开一个终端执行最后一行。端口 18942 用于本次隔离验收。

```sh
python3 data/research/first-factor-screen-evaluate-reopen/isolated.py -m uvicorn ditto_apps.main:app --host 127.0.0.1 --port 18942 --log-level warning
# 另一个终端
.venv/bin/python -B data/research/first-factor-screen-evaluate-reopen/reopen.py
```

工件发布清单摘要为 `017abbdf3c0c664ad4bb2e8b3b77f7aa658138174d9c1805ce9158318d02763d`，Parquet SHA-256 为 `89c1cf667b15f5ac200414aa142fa85168fa5c83a53f965126c2af668aacf89e`，已对回隔离 SQLite 的分区记录。名单、证券日分母和真实样本收益都可在同一保留目录独立复查。此项没有更新正式行情、规范指针、治理状态或部署。
