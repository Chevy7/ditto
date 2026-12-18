# Tushare 接口坑全清单（项目实测史+社区对证）

收录范围：本项目历线全部 Tushare（及配套源 FRED/fuyao/sina）实测坑与已建立的规避。
原始 34 条坑目录（#506/#507，已规避 20/部分规避 13）存于 GitHub 票评论，因账号封禁
不可达，本文档为其**上岸版**并持续增量。维护方式：每张票触碰源行为后回填；
窗口/数据面/门语义变更后先跑 `query market preflight` 三轴复扫（local-044）。

## 0. 设计层已规避（勿破坏的既有防御）

| 防御 | 出处 |
| --- | --- |
| raw bars + `adj_factor` 自算复权（显式锚点），不用 tushare 复权接口 | #503 架构性防御 |
| 复权因子缺失 fail-closed（`AdjustmentFactorMissingError`），曾静默 coalesce 1.0 已修 | #514 |
| 节流唯一权威实现 `sources/throttle.py MinIntervalThrottle` | #516 |
| 按日/单码调用：不传多值 ts_code（通用接口多值产生重复，doc_id=109） | #503 |
| 令牌=keyring（`环境变量 or keyring`）；根 `.env` 应用不读 | #575 |
| 盘后工具非实时接口，不做实时调用 | 社区共识 ✓ |
| 代理降级通道（rights/csrc/fina 非VIP 降级裁决）；`to_thscode` 未识别 B 股前缀显式拒绝 | #517-#523/#516 |
| CLI 回补必须带 `DITTO_STATE_ROOT`（默认状态根日历为空→零 chunk **静默空跑**） | #575 |
| 单日分片+翻页+重复守卫；六端点财报窗口行身份 | #484/#503 |

## A. 身份与键

| 坑 | 要点与处置 | 票 |
| --- | --- | --- |
| 迁码 relabel 不对称 | `daily` 历史回现码；`bak_basic`/`stk_limit` 回当时码、部分日两码皆无。已归一四对：001914←000043(2019-12-16)、001872←000022(2018-12-25)、601360←601313(2018-02-28)、302132←300114(2025-02-17，中航电测更名非成飞集成)。处置=instrument_mapping 别名窗+冻结 scope 别名+双码去重偏好 primary。官方入口 `namechange` 可工具化批量生成 | local-043 C2；社区 issue #918 同款案例 |
| NEEQ/精选层史被现码重标 | BSE 票 pre-BSE 行在 `daily` 现码键下，status/limits 任何按日接口无此史。处置=list_date 下界+BJ 钳北交所开市日 2021-11-15 | local-043 六层 |
| `suspend_timing` 无词表 | 空=全天停牌 99.86%；`09:30-09:30`/BSE 无前导零 `9:32-9:42`/自矛盾 `13:00-9:30`。处置=事实归一化（suspended∧无 bar⇒全天停牌估值），白名单枚举被否决 | local-040；issue #1932 |

## B. 行情与复权

| 坑 | 要点与处置 | 票 |
| --- | --- | --- |
| `pre_close`=复权口径昨收 | 除权日≠昨日 close（=前日 close_qfq）。**已核对不踩**：引擎估值锚用前日 close（join_asof） | 社区；本地复核 2026-11-16 |
| 复权随 `end_date` 动态基准 | 与行情软件口径不同。不涉：adj 自算 | doc_id=146 |
| adj drift 族（ETF） | 512100/510210 价格连续性比例 ADR0016；510500 碎份=floor 公告无现金腿（0.28032483） | local-003 |
| 指数逐码缺行不可见 | index/ETF 缺行曾被静默；修复=逐码完整性 | #511 |
| ETF 三端点 universe 边界 | fund_daily 混 LOF；统一以 etf_basic 为界 | #513 |
| adj_factor 对账零事件语义 | 无事件+主侧存量无变化=正常日 pass+skip；对账需当日 fuyao dump（缺则显式 skip） | #515 |

## C. 状态/停牌/涨跌停

| 坑 | 要点与处置 | 票 |
| --- | --- | --- |
| `daily(t) ⊆ bak_basic(t)` 无承诺 | bak_basic=快照时登记票非成交票：BSE 渐进收录（尾段起点 2023-05..2026-10）、临退市清/漏录（2025-06-18 六只簇）、2016 起才存在且回退只按日整体不按票。处置=「有 bar⇒非停牌」合成（声明清单）+源端按票兜底（候选） | local-043 七层 |
| stk_limit NULL 哨兵 | 编码 A(up≈100000,down=NULL)=新上市前 5 日；B(up=NULL,down=0.0)=退市代码；**停牌行零翻译**（透传）；真实缺行 fail-closed 双消息 | #575 |
| BSE limit 结构性不覆盖 | 244 只 .BJ 91k 行 stk_limit 不服务（2023 起 .BJ limit 在库）；裁决=先不覆盖，.BJ 窗 fail-closed，复议条件=全宇宙构建刚需 | #575 |
| 迁码票 limit 旧码史 | 000022/001914/688033 三只 2014-2019 历史在旧码下（#575 已识别；本次别名+单日 force 收口） | #575/local-043 |
| 主板无涨跌幅门控日=2023-04-10 | 首批注册制上市日，**非规则发布日 02-17**（correctness 实锤 603061） | #515 |

## D. 公司行为（dividend/送转）

| 坑 | 要点与处置 | 票 |
| --- | --- | --- |
| 同公告 gross/net 拆分孪生行 | 每次公告成对返回完整行+净额视图行（601966 形态）；net 视图行剔除 | local-030 |
| 重整/定向转增非持有人分配 | 不向老股东除权分配；46 组剔除 | local-027 |
| 占位行（无比率无现金仅日期） | 源端噪声行剔除（37 组） | local-027 |
| 送转缺 ex 行 | 3 真除权回填（adj 跳变反推 net=prev_close×(1-1/r)，方向勿反） | local-027 |
| 公告时间戳变体 | 选晚**不可通用**（600025×2/689009/002352 最新公告是错的）；逐事件裁决唯一安全 | local-028/030 |
| 现金腿判定 | 必须 `gross>0` 而非 is_not_null（797 组 0.0/null 跨公告孪生实测） | local-030 F2 |
| 同登记日多笔 | 合并取公告轴 max | local-033 |
| 税会分离 | 税务证据降为无税假设默认+有值整组校验 | local-029 |
| dividend 消费者静默丢失 | NULL 误并真 bug+amount 恒 0 两处生产静默丢失（修订收敛修复） | #628 |

## E. 指数/估值/成分

| 坑 | 要点与处置 | 票 |
| --- | --- | --- |
| `index_valuation` 单位=元 | `index_dailybasic`（doc_id=128）的 `total_mv`/`float_mv` 官方与代理实测单位为**元**（旧注「万元」为文档笔误） | #658 4c / local-211 |
| 深成指口径分歧 | 已文档化 dq_rules/index_daily.yml | #473-#475 |
| 三申万指数间歇断供 | 代理断供自愈 | #630 |
| 指数 2dp tick 0.006 | 精度容差常查点 | #473-#475 |
| 双库修订收敛 | knowledge_date=**摄取日**（非业务日）HIGH 根修 | #658 4c |

## F. 基本面/资金面/披露

| 坑 | 要点与处置 | 票 |
| --- | --- | --- |
| pledge_stat 周快照 | end_date=周快照日精确匹配；单次 1000 上限（存量曾被静默截断） | #512 |
| margin 晚发布 | 02:00 滑窗 force 重取；月末 null 形态容忍 | #625/#658B1 |
| hk_hold 多持有者行 | 同日多行撞 unique DQ；季度段跨日 drift 根修；年维护=HKEX 秋季日历 | #626/#658B2/#693 |
| 北向 2024-08-19 制度分段 | 停止每日披露，实测分段 | #626 |
| 财报六端点窗口 | 行身份+错位/影子库校验（fina 错位=#620 收口） | #484/#620 |
| forecast 2024-01-31 | 代理翻页损坏，源端关闭留档 | #629 |
| fx/commodity GMT 收盘 | 发布滞后 vs 单日请求错觉；7 日窗修复 | #629 |

## G. 调度/发布时序

| 坑 | 要点与处置 | 票 |
| --- | --- | --- |
| bak_basic 当日终值 ~21:50 | 17:3x 恒空→EOD 定型 21:50 status+晚间重试 | #583 |
| stock_status 供应商晚发 | 17:36 拉=0 行非异常；状态区间=当日包含语义 | #585 |
| 月块日级丢失 | CHUNK_DAY_FETCH_FAILED 阻断+断点续跑+逐日落账 canonical 身份 | #640 |
| 摄取顺序 | calendar→basic→backfill | #418 |

## H. 限流/配额/权限

| 坑 | 要点与处置 | 票 |
| --- | --- | --- |
| 15000 分之上全是独立付费接口 | 常规接口无 >15000 门槛；yc_cb（国债收益率曲线）独立权限生产不可用 | #503 |
| **空≠无数据** | 权限不足可能回空不报错（FAQ 122）；限流偶发空/timeout。2026-10-10 vintage 整段抓空被记 SUCCESS（体系立票：空窗快照不得登记完成覆盖） | FAQ/local-043 |
| vip 9000 行硬顶 | 边界确定性重复→几何重试 | #196 |
| 15000 分审计结论 | 档位用满，痛点全在源端结构性不覆盖（非配额） | #613 |
| 代理 t.xiaodefa.top | 零公开文档；cn_pmi 回空；fund_* 限频落最保守桶（fu≠f_ 前缀） | #503/#523 |
| 官方档位自带 100000/天 | 客户端配额计数 best-effort | #515 |

## I. 外围源

| 坑 | 要点与处置 | 票 |
| --- | --- | --- |
| FRED 120 req/min | 0.5s 节流+429 专用退避（Retry-After 优先）+确定性 4xx 不重试 | #516 |
| fuyao 429 与 4001 都是限流 | 无公开 QPS；0.1s×2 自适应封顶 2s+2/4/8s×3；dump 文件名北京日界 | #516 |
| sina 字段改名静默 0 行 | Referer+date 守卫**前置** drop_nulls | #516 |

## J. 空响应与摄取框架（体系侧）

| 坑 | 要点与处置 | 票 |
| --- | --- | --- |
| 空响应=SUCCESS+零行快照毒化检查点 | 规划器视空窗为已完成跳过；绕法=`backfill --force`（status 通道已加，F1 修复后失败非零退出）；正法=空窗不登记完成覆盖（立票） | local-043 |
| 补偿闭环只管「失败」 | #623 分类+补偿发现按 (dataset,error_code) 统计待处理失败；「成功但空/部分」不在视野 | #623/local-043 复盘 |
| 覆盖合同粒度 | 「窗×数据集」行数级统计看不见散格（一天 0.2%）；三轴 preflight 补此盲区 | #622/local-044 |

## 对账与工具挂钩

- **跨数据集逐日宇宙对齐**：`query market preflight -s -e [--trading-from]`
  （unknown_status/invalid_limits/no_anchor+第七层 synthesized 单列；输入帧空=响亮失败）
  ——变更后先全轴复扫再上真跑（docs/engineering/testing.md）；候选升级 EOD 常驻
  对账项（全窗 ~20 分钟需降采样）。
- 探针判别力>逐层真跑：一次扫描揭穿六/七层并揪出探针自身两 bug（local-044 实证）。

## 来源

- [suspend_d 文档（doc_id=214）](https://tushare.pro/document/2?doc_id=214) ｜ [issue #1932](https://github.com/waditu/tushare/issues/1932)
- [issue #918 迁码标准案例](https://github.com/waditu/tushare/issues/918) ｜ [namechange（doc_id=100）](https://tushare.pro/document/2?doc_id=100)
- [官方 FAQ（doc_id=122，空≠无数据）](https://tushare.pro/document/1?doc_id=122) ｜ [积分频次（doc_id=290）](https://tushare.pro/document/1?doc_id=290)
- [复权行情（doc_id=146，动态基准）](https://tushare.pro/document/2?doc_id=146) ｜ [每日指标（doc_id=32，万元）](https://tushare.pro/document/2?doc_id=32)
