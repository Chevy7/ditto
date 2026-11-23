# 终审研究⑨ · 扩展性与演进成本：加源、加数据集、加因子的边际成本

- 票：[local-091](../../evidence/734-local-handoff/local-tickets/local-091.md) · 父图：[local-082](../../evidence/734-local-handoff/local-tickets/local-082.md)
- 锚：机构级方法论 × 个人级资源（local-082 Notes，2026-11-23 用户裁决）
- 评估人：zcode-agent · 日期：2026-11-23
- 代码基线：本地 `main` = `3835e0495`（工作树只有文档未提交改动）
- 性质：全新独立重评。不沿用 2026-11-20 两份评估（platform-assessment / post-iteration-reassessment）的评分结论；其票面留证与 local-074/076~081 修复链记录只作证据输入。有界联网取证共 7 次查询（Qlib、LEAN、Feast、Fowler 两处），只读探针 9 次（DQ 技术门、注册表覆盖、因子分层、lint-imports、arch-smells、磁盘余量、数据集引用计数、变更热度、文档时效），均未写生产数据。探针脚本在 `/tmp/ditto-091-probes/`，import-linter 缓存定向到 `/tmp`。

## 一、子面评分表

三级口径：达标 / 条件达标 / 未达标（local-083 产出约定；兄弟报告中的「基本达到」对应「条件达标」）。

| 子面 | 三级判定 | 一句话论据 |
| --- | --- | --- |
| 1 · 加新数据源 / 新数据集的边际成本 | **条件达标** | 六张核心注册表 48/48 一致、数据源之间受 import-linter 合同隔离，但同源同域的单个数据集仍要改约 29 个非测试文件、约 84 处（#627 自报「接线面 21 处」）；DQ 规则只覆盖 29/48，缺列时响亮失败的仅 3/29；完整接入清单只存在于提交信息里。 |
| 2 · 加新因子的边际成本 | **条件达标** | 声明只要 1 条 FactorSpec（约 6 行，现有 122 条），但能按需物化的只有 1 条、认证核心目录只有 12 条；声明不含复权口径，也没有逐因子的数值语义守卫（`value_pe` 自始错义，到 local-078 才被发现）。 |
| 3 · 单写者 / 单机约束的适用边界与升级条件 | **达标** | 「一个发布者、多个读者」与五条升级触发条件成文且具体，湖仓 / feature store / 流式的否决各有对应理由；复核 2026-11-20 裁定仍成立。唯一保留量是发布事务的锁等待尚未实测，随 C1/D2 取证。 |
| 4 · 维护负担（076~081 复发模式） | **条件达标** | 44 项缺陷修复中 29 项（66%）是链内同族复发，五个集中家族各经 4~6 轮；其中 C、E 两族到第 4~5 轮才做根因重构、B 族首轮引入的共享判定到第 5 轮仍未覆盖全部路径，超出仓库自定的「同族二次复发即换根因重构」；A、C、D、E 四族已有根因重构落地，DQ fail-open 与因子语义两族仍是逐项补丁。 |
| 5 · 依赖边界健康度 | **达标** | import-linter 43 条合同全部 KEPT（0 broken、1 条陈旧 ignore 告警），arch-smells 通过，kernel 零第三方依赖（16 文件 1,168 行），生产源码只有 1 处带错误码的 `type: ignore`、无裸 `noqa`；短板在包内体量，不在包间边界。 |
| **总评** | **条件达标** | 包间边界与「拒绝优先」的扩展骨架是机构级的；差距集中在两处可以低成本根除的未收口家族，以及一份缺失的接入清单，不涉及更换架构。 |

## 二、论证

### 2.1 加一个数据集的真实边际成本

**三个一手样本。**

| 样本 | 数据集数 | 规模 | 自述接线面 |
| --- | --- | --- | --- |
| #517~523 七票收官，提交 `531450c50`（2026-10-06） | 11（stock_limit、moneyflow、limit_list、top_list、top_inst、hk_hold、hsgt_top10、fina_indicator、fund_share、fund_portfolio、cyq_perf） | 108 文件，+5,463/−105 行 | 「adapter→mapping→协议暴露→enum/spec/metadata→queries→registry→storage reader/writer→DI→store service→data_writer→CLI→dq→runbook」13 段 |
| #627 持仓披露，提交 `94700f780`（2026-11-02） | 2（top10_holders、top10_floatholders） | 39 文件，+1,429/−25 行 | 「接线面 21 处：Dataset 枚举/spec/metadata/存储/DI/protocols/facade/dispatcher/registry/writer/sparse_pit/queries/CLI×2」 |
| etf_dividend（#761，`cb80b1fc7` / `3a3aeae70`） | 1（标的级，走 instrument 通道） | 现存 16 个生产源码文件 + 2 个取证脚本 | 无自述 |

**按现状逐文件数（以 `cyq_perf` 为样本，标识符精确匹配，见 §六 探针 P7）。**

| 阶段 | 文件 | 处数 |
| --- | --- | --- |
| DQ 规则 | `config/default/dq_rules/cyq_perf.yml` | 1 个新文件，39 行 |
| CLI | `cli/commands/ingest/capital.py`、`cli/commands/backfill/capital.py` | 2 文件 2 处 |
| 应用层查询 / 查询配置 | `queries/capital.py`、`config/queries.py` | 3 处 |
| 摄取注册 / 写入路由 / L3 巡检 | `dataset_registry.py`、`data_writer.py`、`patrol.py` | 5 处 |
| 数据集枚举 | `models/common.py` | 2 处 |
| 数据集规格表 | `catalog/dataset_spec.py`（主键、提供方、分区粒度、域及三张归属集合） | 7 张表 7 处 |
| 元数据 | `catalog/metadata.py` | 4 处 |
| 存储路径 / 覆盖限制 | `config/data_store.py`、`coverage/limits.py` | 4 处 |
| 协议与源门面 | `sources/protocols.py`、`tushare_source.py`、`fundamental_source.py` | 3 文件 |
| 适配器 / 列映射 / 分页表 | `adapters/capital.py`、`adapters/capital_flows.py`、`mappings/capital.py`、`mappings/__init__.py`、`utils/pagination.py` | 5 文件 |
| 存储服务 / 读写端口 / DI | `services/capital_store.py`、`services/deps.py`、`di/capital.py` | 3 文件，含 save、read 各 1 个方法 |
| 存储样板 | `storage/capital/cyq_perf/{__init__,reader,writer}.py` | 3 个新文件，各约 12 行 |
| 准入消费者脚本 | `scripts/evidence/dataset_consumers_708.py` | 1 处 |
| **合计** | 25 个 Python 生产源文件 + 2 个 CLI + 1 个 DQ yml + 1 个脚本 | **约 29 个非测试文件，约 84 处出现** |

另有 11 个测试文件、19 个文档文件引用该数据集。这还是最便宜的情形：同一提供方、同一域（capital）、已有同族先例可抄。换成新的存储域或新的抓取工厂，还要再加 `advance_history.py`、`frozen_history.py`、`instrument_ingestion.py` 一类文件（etf_dividend 即如此）。

**成本的结构：一个事实写在很多张表里。** `dataset_spec.py` 里以数据集名为键的表约 19 张，`metadata.py` 5 张，再加应用层注册表、覆盖限制、DQ yml、覆盖合同。Fowler 把这种「做一种改动却要在很多类里各改一点」叫 Shotgun Surgery（§五-4）。它带来的不只是打字量，还有漏改：

- #517~523 扩展之后，紧接着的 #529（`dd961c887`）修了四类由这次扩展直接造成的漂移——`MarketFetcher` 协议没同步、R2 冻结提供方契约表没同步、两份测试夹具里的字面副本没同步、组合文件导入没登记架构豁免。
- #627 的 correctness 修复有三项与 #517~523 的评审修复同族：披露锚按报告年分片（先例 E3）、回填窗回扩两个季度（先例 I9）、文件锁注入。
- 仓库自己也承认这一点：`docs/architecture/boundaries-and-abstraction-standards.md` L32 把「新数据集和新数据源扩展路径不唯一」列为歧义。

**成本没有失控的部分。**

- 六张核心注册表（应用注册表、主键、提供方、域、元数据、覆盖限制）与 `Dataset` 枚举 48/48 完全一致，覆盖合同 `docs/data/coverage-contract.yaml` 也是 48/48（探针 P2）。#517~523 把枚举从 34 个扩到 45 个，#529 之后加了契约一致性守卫；其后接入的 3 个数据集（#627 两个、#761 一个）的评审记录里没有再出现核心表漂移。
- 每个数据集的存储 reader/writer 各约 12 行，是纯样板；写入路由已参数化并有防缺失 handler 的契约测试（`531450c50` 首段）。
- 包间边界受合同保护：数据源 tushare / fred / fuyao 两两不得互相导入，存储子域之间同样隔离（`.importlinter` L556-584、L592-657）。
- 架构标准已经预见了这个膨胀，反模式表写着「Dataset enum 继续膨胀：enum 变数据目录和规则引擎 → 引入 catalog/spec」（standards L543）。catalog/spec 已引入，但枚举上还挂着一张已弃用的并行清单 `_legacy_asset_class`，按资产类别逐个列举数据集（`models/common.py` L143-186）。生产源码里已没有它的调用方，只剩两条兼容测试；可它仍随数据集扩展被逐个追加（`cyq_perf` 在 L159）。

**DQ 配置的实际工作量与覆盖。** 每个数据集一份 31~43 行的 yml，写起来不贵；贵在它没有兜底。

- 48 个数据集里只有 29 个有 DQ 规则文件。没有规则时 DQ 引擎直接返回 `passed=True`（`quality/engine.py` L78-81）。
- 有规则的 29 个里，只有 3 个（stock_daily、fund_share、dividend）配了 `required_columns`。探针 P1 给 29 份规则各喂一张只有无关列的两行表，其余 26 份返回 0 个问题：`not_null`、`type_check` 遇到缺列直接 `continue`，`unique` 遇到缺列直接 `return None`（`quality/checkers/technical.py` L99、L125-127、L255）。
- local-078 第 11 项「通用摄取质量门」的修复提交 `bfca0f4c5` 只改了这 3 份 yml，是逐数据集补丁，不是根因修复。
- 规则加载没有 schema 校验：规则以 `list[dict[str, Any]]` 原样读入（`quality/spec.py` L231-239），`RuleType` 枚举不参与校验，且与配置里实际使用的记号不同步（`required_columns`、`suspension_contradiction` 不在枚举内）。#529 的教训——type_check 因为键名写错而自始未生效——在机制上仍然可以再发生。

**#630 配方 v2。** 这里的「配方」指工作站备份配方（`apps/backend/src/ditto_apps/scripts/workstation_backup_recipe.py`），它按库和证据树登记，不按数据集登记（全文件只在 L173 的校验 SQL 里出现一次表名 `trading_calendar`）。所以新数据集落进已有的库，配方零改动；只有新增库或证据树才要登记，这正是 v2 的 R3 规则「清单必须含全部库和证据树条目」（提交 `e7f1e193c`）。这一层不构成边际成本。

### 2.2 加一个数据源与准入 readiness

**加源的成本看四个现存样本。** `sina` 是最小的一个：自有 3 个文件（`__init__`、`client`、`source`），另有 11 个集成点（`commodity_fetcher.py`、`coordinator.py`、`coordinator_factory.py`、`queries/commodity.py`、`config/data_source.py`、`coverage/limits.py`、`di/runtime.py`、`di/sources.py`、`models/__init__.py`、`models/source_codes.py`、`services/source_accessor.py`）。`fuyao` 因为承担跨源对账和 dump 回补，生产源码里有 44 个文件引用它；`fred` 44 个，`tushare` 162 个。量级上，一个不带对账职责的新源约 14 个生产文件，成本主要随它承担的职责（对账、回补）增长，而不是随「是一个源」增长。

凭据入口有一处硬编码：`apps/backend/src/ditto_apps/registry/infra/config.py` L111 的 `_RUNTIME_SECRET_REFS = (("tushare", "token"), ("fred", "api_key"))`，keyring 只为列在这里的两个凭据做解析。从代码看，一个需要凭据的新源要加进这一行，再补 `config/data_source.py` 的解析模型和 env 文件说明。

#575 留下的两条运维教训写进了 `docs/data/tushare-interface-pitfalls.md`：令牌只认环境变量或 keyring，根 `.env` 应用不读（L16）；CLI 回补必须带 `DITTO_STATE_ROOT`，否则默认状态根日历为空，零 chunk **静默空跑**（L19）。第二条本身就是一个「静默无操作」的同形缺陷。需要说明的是，票面把 #575 称作「新源接入」并不准确：该提交（`50bbe8a29`）处理的是涨跌停哨兵编码、令牌过期与行级补数通道；它对接入成本的价值是这两条凭据与状态根的教训。

**准入 readiness 是手工维护的冻结清单。** 覆盖合同 48/48，但 #711 正式分母冻结为 47 项，`etf_dividend`「另记」，不在 `readiness-711-2026-11.md`，也不在 `scripts/evidence/dataset_consumers_708.py`（探针 P2）。这是有意的冻结（`local-080.md` L62 裁决 1），不是漂移；代价是新数据集默认不在正式准入门内，进入必选用途前必须手工纳入。

### 2.3 加一个因子

| 层 | 现有数量 | 需要做什么 | 位置 |
| --- | --- | --- | --- |
| 声明 | 122 条（108 条表达式、14 条 Python） | 加 1 条 `FactorSpec`：id、表达式、依赖、说明，约 6 行 | `factors/alpha.py` 等 12 个分类文件 |
| 可按需物化 | 1 条（`momentum_1m`） | 依赖闭包在 `dependency_registry` 与运行时供数两侧就绪后，手工加入白名单 | `services/spec_registration.py` L38-40 |
| 认证核心目录 | 12 条 | 手写描述符（回看窗口、是否复权、市场字段、物化中间量）与预处理合同 | `factors/core_daily_catalog.py` L88-101、`core_daily_contracts.py` |

122 条因子里，38 条只依赖 `market.*`，31 条引用其他因子，30 条依赖财务字段（探针 P3）。依赖构成上，多数表达式因子具备晋级的条件，但三层之间没有自动通道，也没有「声明了却不能物化」的提示。

三个与扩展直接相关的缺口：

1. **声明不带复权口径。** 兄弟报告 06（G2，`06-factor-chain.md` L86、L131）实证：唯一治理因子 `momentum_1m` 的派生物化按原价算，策略装配路径按 hfq 读，除权证券两条路径值不同。`FactorSpec` 没有这个属性，新加的任何价格比值类因子都会默认继承 `adj_type="none"`。
2. **没有逐因子的数值语义守卫。** `test_factor_definitions.py`（L98-312）只验结构：能编译、无环、id 合法、依赖可解析。`value_pe` 说明写「逆 PE」、实现取 `-PE`，亏损证券排第一。这条声明自 2026-05-07（`6175b87e2`）起就是这样，被一条正式策略使用，约六个半月后由 local-078 的评审手算发现（`2026-11-22-ditto-data-release-review.md` L29）；数值测试 `test_value_pe_ranks_visible_earnings_yield` 等是 `bfca0f4c5` 才补的。
3. **版本靠手工字典。** `BUILTIN_FACTOR_VERSIONS = {"value_pe": 3}`（`factor_registry.py` L61），改了因子语义而忘记升版，没有机制会拦。

所以加因子的登记成本很低，真实成本在认证和语义核对，而这一步目前靠评审而不是靠守卫。

### 2.4 复发模式：076~081 修复链的归类

**分母先说清楚。** 票面写「63 项修复」。按票面编号可核对的是 67 个编号项：local-076 五项、local-077 七项、local-078 十三项、local-079 八项、local-080 三十四项；local-081 不另编号，它把 080 的三十四项重新分级并新增七处代码缺口。63 无法由任何一票的编号复现，最接近的还原是 67 减去 076/077 的四个纯取证或用途项（076-T5、077-T5/T6/T7）。本报告以可核对的 67 为准，逐项归类见附录。

67 项里，**44 项是缺陷修复**（含性能修复与生产补偿），23 项是自然取证、回归验证、用途触发或暂缓。编号数不等于修复数：080 的三十四项里只有 9 项被列为必修，其余是待实测 13 项、按用途 11 项、暂缓 1 项（`local-080.md` L91-94）。

**归类规则。** 一项归入某家族，条件是它的根因与家族内已有条目同属一个抽象缺口（同一事实被多处各自解释，或缺一个应有的概念），而不是现象相似。某项若不是该家族在链内的首次出现，记为「同族复发」。

| 家族 | 抽象缺口 | 链内条目（轮次） | 修复轮数 | 是否已有根因重构 |
| --- | --- | --- | --- | --- |
| **A · 截面与成员时点资格** | 「谁在池内、截面何时就绪、分母是谁」由对齐阶段、成员证据、评价门、派生包装、治理读侧各判一次 | 078-03；079-01/02/07；080-A1/A2/A3/A4（081 再现入池反例、全市场误拒、派生窗口缺日） | 4 | **有（第 2 轮启动）。** 2026-11-22 重构设计 §2「因子决策截面」，应用层一次生成合格成员、来源依据与缺失原因（design L44-55）；`local-081-validation.md` L9「先确定整个截面资格再投影证券」，时间语义升到 v5 |
| **B · 市场级覆盖与完成凭据** | 「一次响应算不算覆盖整个市场」缺一个一等概念；市场级与单标级凭据不分型；ETF 身份分类散在适配器 | 076-T2/T3；077-T2；078-07/08；080-B4；081-B4（别名折叠，11-22 21:41~21:52 三连补丁 `9a8b45e3d`/`297d34de4`/`d9a0d7fe8`） | 5 | **部分。** 076 起有共享判定 `FundShareCoverage`（「在摄取、读取、跳过三处用同一个带日期的市场分母」，`fund_share_coverage.py` L23-24）；079 读侧重构让单项与批量共用入口（design L38）。别名折叠仍在适配器里逐例补 |
| **C · 发布事实与回执恢复** | SQLite 确认了发布，业务回执靠提交后的回调写入，两者之间的事实崩溃后无法重建；恢复入口不止一个 | 076-T4；077-T3；078-06；079-05；080-C4/C7（081-C7） | 6 | **有（第 4 轮）。** 重构设计 §3：发布登记与指针切换同一目录事务持久化，worker、截止、CLI 共用登记恢复（design L67-71）；080-C4 以 33 项回归覆盖（`local-080.md` L205） |
| **D · 回测产物的完成语义** | 安装、登记、产品可读、领取由不同调用各自解释；索引绑定绝对安装位置 | 078-01；079-03/04；080-C5（081 HTTP 入口无持久领取）；081-E1 报告坏件静默换基准 | 4 | **有（第 2 轮）。** 完成入口收敛为「暂存→完整安装→登记→产品可读」，索引改存根下相对身份（design L61-65）；之后两轮都是重构没覆盖到的新入口（HTTP 入口、报告读回） |
| **E · 读侧工作量随全局历史增长** | 查询范围大于请求范围；按数据集循环内重算生命周期 | 077-T4；079-06/08；080-A5；080-D3（081-D3） | 4 | **有，但来得最晚。** 079-06 是批读与复用的局部优化，080 独立复评仍测得 55 秒与单数据集 27 秒（`local-080-independent-review.md` L24）；到 081-D3 才把查询限定到相关修订链（`local-081-validation.md` L15） |
| F · 结构校验 fail-open 与死配置 | DQ 规则对缺列静默通过，规则加载无 schema 校验 | 078-11 | 1（链前已有 #529、#434、local-021/023/024） | **没有。** 只补了 3 份 yml，见 §2.1 |
| G · 因子与财务值的语义口径 | 声明与实现、价格与 EPS 的股本口径各解释一次 | 078-02；080-B6（081-B6） | 2 | **没有。** 逐因子修（`value_pe@3`），声明层未加属性，守卫未进注册表 |
| H · 不可计算或非法值被当作有效值 | 有限性检查只在部分入口做 | 078-10；078-13 | 2（链前已有 2026-11-20 的 ±∞ 计入覆盖） | 逐入口修，未集中 |
| J · 恢复点与备份范围 | 配方清单与业务实际留存的范围不同步 | 078-12；080-C6 | 2 | 配方已扩到收盘证据树与报告相对身份；C6 正式恢复点被用户取消，归维度 ④ |
| K · 策略事实未传播到执行入口 | 调仓频率、资格判断在预检、作业、引擎各有一份默认值 | 076-T1；077-T1 | 2 | 各自修复，见 077-T1 的统一频率解析 |
| M · 修订的多版本留存 | 适配器把历史公告折叠成最新值 | 076-T5（用途触发）；080-B2 实施 | 2 | 080-B2 已修（`local-080-full-review.md` L15） |
| 单例 | 引擎窗尾（078-04）、部署身份漂移（078-05）、单条坏回执拖垮整段扫描（078-09） | 3 项 | — | 各自修复 |

**结论。**

- 44 项缺陷修复里，**29 项（66%）是链内同族复发**。另有六个条目虽是各自家族在链内的首次出现，链前却已有同形缺陷，算上它们是 **35 项（80%）**：076-T2（local-043 的「空响应记 SUCCESS 毒化检查点」，`local-043.md` L119）、076-T1（2026-11-20 的预检缺口，`post-iteration-reassessment.md` L44-48）、078-05（local-043 的「服务器 env 陈旧」，L114）、078-09（local-019/031 的单任务失败拖垮链尾，以及 2026-11-20 的撤销拖垮列表）、078-10（2026-11-20 的 ±∞ 计入覆盖，`platform-assessment.md` L61）、078-11（#529、#434）。
- 五个集中家族（A~E）占 30 项（68%），全部是「同一事实被多处各自解释」。
- 仓库自己的规则是「同族 finding 二次复发即停止局部 patch，换根因重构」（全局 AGENTS.md）。A、D 两族在第 2 轮就做了根因重构，合乎规则；C 族到第 4 轮、E 族到第 4~5 轮才做根因处理；B 族第 1 轮就引入了共享判定，却到第 5 轮仍未覆盖身份分类这条路径。后三族超出规则。
- 收敛是真的，但只有隔离回归证据。变更热度能说明原因：2026-11-21~23 共 70 个提交，`frozen_history.py`（4,556 行）被改 16 次，`close_session.py`（1,432 行）14 次，`canonical_data.py` 12 次，`etf.py` 适配器 8 次。同一个文件在一条修复链里被六轮评审反复打开，每一轮都在同一块代码上找到下一个同族实例。自然窗口（C1、C2 五日）能否不再出现同族 P0/P1，目前没有证据。

**每个家族再复发怎么办。**

| 家族 | 再复发时的处置 |
| --- | --- |
| A | 直接判为重构未覆盖的新入口，禁止在入口处补丁；新入口必须经同一个截面资格对象取数，并补一条「池外迟到不改池内统计」的哨兵测试 |
| B | 把「交易所标的 / 场外 / 别名折叠」从 `adapters/etf.py` 提成带金标夹具的独立判定；以 11-19、11-20 两日原件（1,721 / 1,722、1,723）为固定回归正例 |
| C | 任何新的收盘相关入口（CLI、页面、定时任务）不得直接读回执文件，必须读发布登记；评审以「提交后、回执前退出」为必测点 |
| D | 任何新的执行入口（HTTP、CLI、Prefect）必须走持久领取与同一完成入口；以「安装前进程退出」为入口上线的前置测试 |
| E | 读侧新增查询必须带请求范围并留一次执行计划或 SQL 计数证据；出现「范围很小却全表扫描」即视为同族复发 |
| F、G | 这两族还没做根因，见 §三 差距 1、3；做之前每新增一个数据集或因子，都要在评审里显式核对必需键与数值语义 |

票面取证指路里的两处例子需要更正。其一，「四表 on_duplicate 改响亮失败（local-017-024）」与票面实际内容不符：local-017 是集成测试缺令牌、018 是不可达风险关闭、019 是超时与对账尾巴、020 是两融晨窗、021 是零行载荷 schema、022 是 fund_div 字段、023 是 share_float 字段、024 是 namechange 静默丢行；on_duplicate 贯通出自提交 `cccb44eb4`（local-021/022）。其中 021、023、024、019 确实是 F 族与单例族的链前同形。其二，#641 的 atomic_write 是反例：共享 tmp 路径在平台原语里一次修好、所有写入者同时受益（`ad48eb0e9`），之后没有复发记录——它是「在拥有该规则的那一层修一次」的样板，不是复发家族。

### 2.5 单写者与单机约束：适用边界和升级条件

既有裁定维持。`docs/design/2026-11-17-personal-quant-data-architecture.md` L20 定下「一个发布者、多个读者；不新增独立数据服务、消息总线、分布式调度或在线 feature store」，并说明构建内部的并行计算不等于多发布者并发提交。L192-200 列出四个当前不引入的候选（Delta-rs、PyIceberg、DuckDB 第二查询轨、独立 PIT/feature 服务）和各自理由，升级条件是具体且可观察的：窄目录开始需要多写者冲突控制、通用行级 MERGE、复杂 schema/分区演进、跨机器对象存储或多计算引擎时，停止扩写自建协议；分钟线触发容量与布局基准，不自动触发分布式平台。2026-11-20「单机单写足够、湖仓/feature store/流式不做」的裁定与此一致，本轮没有发现需要重开的证据。

与扩展直接相关的两点：

- **读侧已不再随事件累积线性恶化，但完成时间比兄弟报告 08 的描述晚一轮。** 08 报告 L44 把有界查询归于 local-079；按留证，079 是批读与复用，080 独立复评仍测得全局扫描，真正限定修订链的是 081-D3（`local-081-validation.md` L15：48 项单日暖态 p95 420 毫秒降到 2.6 毫秒）。广范围日期查询在匹配 44,465 个快照时 p95 仍为 2.86 秒（同上），贴近 3 秒预算。建议裁决票以 081-D3 为准，这一处不影响 08 的子面结论。
- **单写者边界内有一个没量过的量。** 现有批发布在准备调用前就开启 SQLite 写事务，发布期间的真实锁等待尚未测量（design L71）。C1/D2 自然窗口会取到，不需要额外工作。磁盘余量本轮探针为 8.5 GiB（228 GiB 单卷，95% 已用），它是单机约束下最先触顶的资源，归维度 ⑧。

### 2.6 依赖边界健康度

| 检查 | 本轮结果 |
| --- | --- |
| import-linter（缓存定向 `/tmp`） | **43 kept，0 broken**，1 条告警：`ditto_apps.registry.** -> ditto_agent.sandbox.**` 这条 ignore 已无匹配。2026-11-20 的平台评估（L23）记录过一条未匹配的 ignore 告警，本轮仍在 |
| arch-smells | 通过（9.2 秒） |
| kernel | `pyproject.toml` 无任何依赖声明；16 个文件 1,168 行，无第三方导入；合同「Kernel must not depend on other layers」KEPT |
| 抑制注释（生产源码） | `type: ignore` 仅 1 处且带错误码（`model_inference.py` L232）；无裸 `noqa`；带码 `noqa` 主要是 S608（SQL 字符串拼接，54 处）、PLC0415（19 处）与复杂度类（PLR0911/0913、C901，约 27 处） |
| 豁免维护 | `.importlinter` 共 13 条 ignore，其中 8 条在组合根（`ditto_apps.registry`），其余标注为逐步收紧的边界或既有债务；24 处声明未匹配时只告警、1 处报错 |

包间边界是健康的。生产源码里只有 2 个文件使用 `TYPE_CHECKING`（`close_events.py`、`sources/sina/source.py`），未见用于绕开合同。短板在包内：

| 包 | 生产源码行数 | 文件数 | 测试行数 |
| --- | --- | --- | --- |
| application | 150,753 | 469 | 170,954 |
| apps/backend | 74,933 | — | — |
| data | 57,588 | 390 | 62,196 |
| features | 21,429 | 127 | 20,559 |

`application` 平均每文件 321 行，但头部很重：`frozen_history.py` 4,556 行、`service_factory.py` 1,997 行、`data_writer.py` 1,863 行。2.4 里的热点文件与这些巨型文件高度重合。import-linter 管的是包与包之间，管不了 4,556 行文件内部的职责混杂，而复发恰恰发生在文件内部。

### 2.7 「只有作者能维护」的对抗检查

| 引导材料 | 现状 |
| --- | --- |
| 扩展 Playbook §8.1~8.6（standards L442-535）：新增数据集、数据源、因子、回测执行模型、API、质量规则 | 六类扩展都有「应放 / 不应放」的目录级指引，骨架是对的；但它只回答「放哪个包」，不回答「要改哪几张表」。§8.1 是七条粗粒度目录，全文最后修改 2026-10-04，早于其后接入的 14 个数据集（枚举从 34 个到 48 个） |
| `packages/data/src/ditto_data/sources/README.md` | 自述「v0.6.0，最后更新 2026-04-08」，git 最后修改 2026-10-03；目录树没有 `sina`，数据源接口清单不含 `fetch_stock_limit`、`moneyflow` 等；全文 40 处 `fetch_*`，协议里实际有 53 个 `fetch_` 方法 |
| 完整接线清单 | 只在两处提交信息里（`531450c50` 的 13 段、`94700f780` 的 21 处），不在任何文档 |
| 一致性守卫 | 成对且部分手工枚举：`test_datasets_unit.py` 只列 18 个数据集成员；`test_type_check_rule_wiring_unit.py` 手工导入 22 个列映射；没有一条遍历全部 48 个 `Dataset` 的穷举守卫 |

好消息是核心注册表事实上保持了一致（48/48），说明「缺一项就 fail-closed」的查找和成对守卫在起作用。坏消息是一个新会话里的 agent 或未来的贡献者要接第 49 个数据集，最可靠的说明是去读 git log。这份清单的成本很低（见差距 5），不值得带着。

## 三、差距清单

| # | 差距 | 严重度 × 修复成本 | 建议处置 |
| --- | --- | --- | --- |
| 1 | **DQ 技术门对缺列静默通过，且规则加载无 schema 校验。** `required_columns` 仅 3/29；无规则文件的 19 个数据集在 DQ 引擎层直接 `passed=True`；`RuleType` 枚举与配置记号不同步。 | **高（潜在）× 低** | F 族在链前（#529、#434）和链内（078-11）已反复出现，按根因修复处理，在下一个数据集接入之前完成：① `not_null`、`unique`、`type_check` 对缺列响亮失败，或由 `dataset_spec` 的主键声明自动推导必需键；② `DQSpec` 加载时按 `RuleType` 校验规则名与键；③ 加一条遍历 48 个 `Dataset` 的穷举守卫。预计一个工作日以内。本研究没有逐个核对那 19 个数据集在适配器或存储层是否有等效校验，修复时一并核对 |
| 2 | **ETF 身份与市场分类（B 族）仍靠适配器内补丁收敛。** 终审前夜 11 分钟内三连补丁。 | **高 × 中** | 把「交易所标的 / 场外 / 别名折叠」提成带金标夹具的独立判定，市场级与单标级完成凭据分型；以 11-19、11-20 原件为固定回归正例。随 B4 补偿后的自然窗口验证 |
| 3 | **因子声明缺复权口径属性与数值语义守卫。** `value_pe` 自始错义；`momentum_1m` 物化用原价而策略路径用 hfq。 | **高 × 低** | `FactorSpec` 增加复权口径字段；凡进入核心目录或策略信号的因子必须带手算数值金标（参数化测试），并要求语义变更时升版。与 06 报告 G2 的处置合并 |
| 4 | **复发治理没有机制。** 五大家族各经 4~6 轮；C、E 两族到第 4~5 轮才做根因重构，B 族的共享判定没有覆盖全部路径，三族超出仓库自定的二次复发规则。 | **中 × 低** | 评审分诊时登记「缺陷家族」；同族第二次出现即开重构票，第三次出现冻结该入口的局部补丁。以本文附录为第一版家族台账 |
| 5 | **接入文档缺失或陈旧。** 完整清单只在提交信息；sources README 最后修改于 2026-10-03，落后代码七周且缺一个数据源。 | **中 × 低** | 新增一份权威接入清单（以本文 §2.1 的表为底），README 随每次接入更新；用穷举守卫替代手工枚举的测试。半天 |
| 6 | **每个数据集约 29 个非测试文件、二十余张并行注册表。** 其中一张（`_legacy_asset_class`）已无读者却仍在被追加。 | **中 × 中** | 现阶段不重构。先加一条「每个 `Dataset` 在核心注册表均有登记」的穷举守卫，把现状 48/48 锁住；单一声明对象的重构按候选缺陷 1 的触发条件启动 |
| 7 | **因子三层之间没有自动晋级。** 122 / 1 / 12。 | **中 × 中** | 维持「因子由消费者驱动」的 2026-11-20 裁定；差距 3 完成后，F1 启用时一次性评估扩大 `DEFAULT_MATERIALIZABLE_FACTOR_IDS` |
| 8 | **准入分母是手工冻结清单。** 47 项，`etf_dividend` 另记。 | **低 × 低** | 保持冻结；新数据集承担必选用途前必须显式纳入合同与消费者脚本 |
| 9 | **发布事务锁等待未实测。** | **低 × 低** | 随 C1/D2 自然窗口取证，无额外工作 |
| 10 | **`.importlinter` 卫生。** 一条陈旧 ignore；24 处未匹配只告警。 | **低 × 低** | 删那一行；告警级别维持现状 |
| 11 | **测试枚举手工维护。** `test_datasets_unit.py` 只列 18 个数据集成员。 | **低 × 低** | 改为遍历 `Dataset`，并入差距 1 的穷举守卫 |

## 四、候选可接受缺陷

| # | 缺陷 | 触发条件（升级为必修） | 复核时点 |
| --- | --- | --- | --- |
| 1 | 每数据集约 29 个非测试文件的接线成本，未做单一声明重构 | ① 12 个月内新增超过 5 个数据集；② 核心注册表出现任何不一致（穷举守卫变红）；③ 非作者成员开始接入数据集 | 每次接入新数据集之后；local-092 签署时 |
| 2 | 19 个数据集在 DQ 引擎层没有规则（显式 pass） | 任一进入必选用途，且核对后确认适配器或存储层也没有等效的必需键校验；优先核对 stock_status、etf_reference、namechange、st_history、etf_dividend、top10_holders | 与差距 1 一并处理；F5 补源或任一新用途启用前 |
| 3 | 因子三层无自动晋级（122 / 1 / 12） | 第二条自动因子规格启用；或任一新因子进入策略信号、次日建议 | F1 启用门（`local-080.md` L157） |
| 4 | 巨型热点文件未按职责拆分（`frozen_history.py` 4,556 行等） | 同一文件在一条修复链里再次成为两个以上同族 P0/P1 的所在 | 每条修复链收口时 |
| 5 | 没有缺陷家族台账，二次复发规则靠评审自觉 | 任一家族在 C2 五日窗内出现第三次同族修复 | 2026-11-28 晨（第五个交易日 11-27 的 07:30 复查之后）与 local-092 签署时 |
| 6 | 单机单写与 SQLite + 不可变 Parquet 的自建提交协议 | 设计 L200 的五个条件之一成立，或分钟线需求被重开 | 分钟线或补源裁决重开时 |
| 7 | `.importlinter` 一条陈旧 ignore、未匹配只告警 | 告警超过 3 条，或任一合同转为 broken | 季度维护窗口 |
| 8 | 准入分母为手工冻结清单 | 新数据集承担必选用途而未纳入合同 | 每次数据集进入必选用途之前 |

候选 2 与差距 1 有重叠：差距 1 是机制修复（让缺列响亮失败），候选 2 是修复之前那 19 个数据集的临时状态。裁决票若把差距 1 列入残余计划，候选 2 可以并入。

## 五、业界锚引用

以下为有界联网取证得到的一手资料，只作方法论锚。Ditto 的成本高于这些工具，是因为它同时承担知识日、提供方合同、覆盖限制、完成凭据与准入合同；对标的是「一个扩展点写在多少地方」，不是总工作量。

1. **Qlib 数据层**（[qlib.readthedocs.io · Data Layer](https://qlib.readthedocs.io/en/latest/component/data.html)）：新数据走 `scripts/dump_bin.py` 把 CSV/Parquet 转成 `.bin`，要求至少含 open、close、high、low、volume、factor；特征是表达式字符串（如 `Ref($close, 60) / $close`），自定义算子继承 `Operator`；页面写明「PRs for new data source are highly welcome!」。页面没有给出通用的 Provider 扩展 API，只通过 `qlib.init(provider_uri=...)` 选数据目录。对照：Ditto 的因子声明同样是表达式（与 Qlib 同构），数据集接入则多出 PIT 与准入两层。
2. **LEAN 自定义数据**（[Custom Data · Research Environment](https://www.quantconnect.com/docs/v2/research-environment/datasets/custom-data)、[JSON Format Example](https://www.quantconnect.com/docs/v2/writing-algorithms/importing-data/streaming-data/custom-securities/json-format-example)）：「To define a custom data type, inherit the BaseData (C#) / PythonData (Python) class and override the GetSource and Reader methods」，再用 `self.add_data(...)` 订阅——一个类即一个新数据集。对照：Ditto 的 `sina` 源是 3 个自有文件加 11 个集成点，这些集成点是来源编码、DI 与协调器接线、覆盖限制和查询门面，LEAN 的自定义数据类不承担这些职责。
3. **Feast 特征视图**（[docs.feast.dev · Feature view](https://docs.feast.dev/getting-started/concepts/feature-view)）：一个特征视图是一次 `FeatureView(...)` 实例化，约 6~10 行 Python，由 `feast apply` 注册，页面未要求任何单独的登记步骤。对照：Ditto 的 `FactorSpec` 声明成本与之相当，差别在声明之后没有自动通道。
4. **Shotgun Surgery**（[refactoring.guru](https://refactoring.guru/smells/shotgun-surgery)，出自 Fowler《Refactoring》的 Bad Smells 章）：「Making any modifications requires that you make many small changes to many different classes」，处置是把行为收拢到一个类。§2.1 的 29 个文件是这条气味的直接实例。
5. **Rule of Three**（[Wikipedia · Rule of three (computer programming)](https://en.wikipedia.org/wiki/Rule_of_three_(computer_programming))，Don Roberts 提出、Fowler 收入《Refactoring》）：「The first time you do something, you just do it. The second time … you wince at the duplication … The third time you do something similar, you refactor.」Ditto 的全局约定更严（二次即重构）；§2.4 显示 C、E 两族到第 4~5 轮才做根因重构，B 族首轮引入的共享判定到第 5 轮仍未覆盖全部路径。

既有文档里已引用、本轮未重新查询的锚：Zipline bundle、Delta-rs、PyIceberg（`docs/design/2026-11-17-personal-quant-data-architecture.md` L196-200）。

## 六、证据引用

**票与评审（相对 `docs/`）**

- `evidence/734-local-handoff/local-tickets/local-091.md` L13（Question 五子面）、L18（复发指路）、L20（横向对抗点）
- `evidence/734-local-handoff/local-tickets/local-082.md` L18-20（锚、全新评估、联网与探针授权）
- `evidence/734-local-handoff/local-tickets/local-076.md` L47-53；`local-077.md` L55-63；`local-078.md` L64-78；`local-079.md` L61-70；`local-080.md` L89-94（工单分类）、L100-162（34 项）、L205（C4 33 项回归）；`local-081.md` L88-123
- `evidence/734-local-handoff/local-081-validation.md` L9-16（A1/A4、C5、C7、D3、E1 首批证据）、L92-112（B4 实源复验）、L114-135（C6）、L147-175（11-23 切换、补偿、清理）
- `evidence/734-local-handoff/local-080-full-review.md` L15（B2 的 NAV 修订修复）
- `evidence/734-local-handoff/local-tickets/local-043.md` L114-119（空响应记 SUCCESS、env 陈旧）；`local-017.md` ~ `local-024.md` 票面（各 L1-12）
- `research/2026-11-21-ditto-data-boundary-audit.md` L24-50；`research/2026-11-21-ditto-local-076-reassessment.md` L26-29；`research/2026-11-22-ditto-data-release-review.md` L28-40；`research/2026-11-22-ditto-local-078-post-release-review.md` L28-35、L39-53；`research/2026-11-22-ditto-local-079-post-release-review.md` L32-39、L47-54；`research/2026-11-22-ditto-local-080-independent-review.md` L16-24
- `research/2026-11-20-ditto-data-platform-assessment.md` L23、L61、L69；`research/2026-11-20-ditto-data-post-iteration-reassessment.md` L18、L44-52
- 兄弟报告：`research/data-final-review-2026-11-23/06-factor-chain.md` L86、L131；`08-performance-resource.md` L17-18、L44

**设计与架构**

- `design/2026-11-22-ditto-data-boundary-refactor.md` L9-15（八项归三组）、L33-41（来源资格读侧）、L44-55（因子决策截面）、L57-73（可恢复的完成语义；L71 锁等待未测）
- `design/2026-11-17-personal-quant-data-architecture.md` L20、L194-200
- `architecture/boundaries-and-abstraction-standards.md` L32、L442-535（扩展 Playbook §8.1~8.6）、L543
- `data/tushare-interface-pitfalls.md` L16、L19；`data/coverage-contract.yaml`（48 个数据集键）；`data/readiness-711-2026-11.md` L3、L38

**代码与配置**

- `packages/data/src/ditto_data/quality/engine.py` L78-81；`quality/checkers/technical.py` L99、L125-127、L250-251、L255、L281-313；`quality/spec.py` L10-28、L231-239；`config/default/dq_rules/stock_daily.yml` L7-8、`cyq_perf.yml`（全 39 行）
- `packages/data/src/ditto_data/models/common.py` L46-141（`Dataset` 48 个成员）；`catalog/dataset_spec.py` L154-634；`catalog/metadata.py` L187-731
- `packages/application/src/ditto_application/fund_share_coverage.py` L23-24
- `packages/features/src/ditto_features/factors/factor_registry.py` L61-76；`factors/alpha.py` L28-39；`factors/core_daily_catalog.py` L88-101；`services/spec_registration.py` L38-40；`packages/features/tests/unit/factors/test_factor_definitions.py` L98-312；`packages/application/tests/unit/process/execution/test_factor_backtest_integration.py` L603、L637
- `apps/backend/src/ditto_apps/registry/infra/config.py` L111；`apps/backend/src/ditto_apps/scripts/workstation_backup_recipe.py` L85-180
- `.importlinter`（43 条合同；L103-105、L332、L367、L447、L538、L556-584、L592-657）；`packages/kernel/pyproject.toml`
- `packages/data/src/ditto_data/sources/README.md` L3-5 及全文；`packages/data/src/ditto_data/sources/protocols.py`（53 个 `fetch_`）；`packages/application/tests/unit/process/ingestion/test_datasets_unit.py` L25-71
- 提交：`531450c50`（#517-523）、`dd961c887`（#529）、`94700f780`（#627）、`e7f1e193c`（#630）、`ad48eb0e9`（#641）、`50bbe8a29`（#575）、`cccb44eb4`（local-021/022）、`bfca0f4c5`（local-078）、`cb80b1fc7` / `3a3aeae70`（#761）、`9a8b45e3d` / `297d34de4` / `d9a0d7fe8`（2026-11-22 21:41-21:52 ETF 别名三连补丁）

**本轮只读探针**（脚本 `/tmp/ditto-091-probes/`，2026-11-23 09:15-09:35）

| 探针 | 做了什么 | 结果 |
| --- | --- | --- |
| P1 `dq_probe.py` | 对 29 份 DQ 规则运行 `TechnicalChecker`，输入为只有无关列的两行表 | 3 份响亮（dividend、fund_share、stock_daily），26 份 0 个问题；配置里 3 个记号不在 `RuleType` 枚举内 |
| P2 `registry_probe.py`、`contract_count_probe.py` | 48 个 `Dataset` 成员在 11 处注册表的登记情况 | 应用注册表、主键、提供方、域、元数据、覆盖限制均 48/48；DQ 规则 29/48；覆盖合同 48/48（以 yaml 加载复核）；readiness-711 与 708 消费者脚本各 47/48（缺 etf_dividend）；备份配方按库登记 |
| P3 `factor_tiers_probe.py` | 导入 `ALL_FACTOR_SPECS`、核心目录、默认可物化集合与依赖构成 | 122 / 12 / 1；14 条 Python 计算，38 条只依赖 `market.*`，31 条引用其他因子，30 条依赖财务字段 |
| P4 `lint-imports --cache-dir /tmp/...` | 全部导入合同 | 43 kept，0 broken，1 warning |
| P5 `check_architecture_smells.py` | 架构气味 | 通过 |
| P6 `df -h` | 数据卷余量 | 228 GiB 中可用 8.5 GiB（95%）；`data/` 15G |
| P7 `rg` 标识符计数 | 各数据集、各数据源在生产、配置、测试、文档中的文件引用数 | cyq_perf：25 + 2 + 1 + 1，84 处，测试 11，文档 19；源：sina 14、fred 44、fuyao 44、tushare 162 |
| P8 `git log --since --name-only` | 2026-11-21~23 的文件变更热度 | 70 个提交；frozen_history 16、close_session 14、canonical_data 12 |
| P9 README 时效 | grep 数据源与接口名、git 最后修改时间 | sina 0 处；最后修改 2026-10-03；枚举最后修改 2026-11-10 |

**本研究没有验证的事项。** 19 个无 DQ 规则的数据集在适配器或存储层是否有等效的必需键校验；接线点计数基于标识符文本匹配（含注释行），是近似值；家族归类是评估人的判断，规则与逐项表已给出以便复核；修复链的收敛只有隔离回归证据，C1/C2 自然窗口尚未落地；联网只查了文档页，没有读 Qlib 的 Provider 源码级扩展接口。

## 附：076~081 修复链逐项归类

性质：修复 / 回归（含修复）/ 取证 / 用途。「复发」指该家族在链内的非首次出现。

| 票·项 | 性质 | 家族 | 备注 |
| --- | --- | --- | --- |
| 076-T1 财务回测资格 | 修复 | K | 链前同形：2026-11-20 P0 预检缺口 |
| 076-T2 ETF 份额覆盖 | 修复 | B | 家族首现；链前同形 local-043 |
| 076-T3 市场日账粒度 | 修复 | B | 复发 |
| 076-T4 双范围回执及恢复 | 修复 | C | 家族首现 |
| 076-T5 历史 NAV 修订 | 用途 | M | 延至 080-B2 实施 |
| 077-T1 调仓频率与旧回测 | 修复 | K | 复发 |
| 077-T2 ETF 份额分母与市场回执 | 修复 | B | 复发 |
| 077-T3 跨日恢复待办 | 修复 | C | 复发 |
| 077-T4 交互性能 | 修复 | E | 家族首现 |
| 077-T5 自然夜链与 Fuyao | 取证 | — | |
| 077-T6 / T7 | 用途 | — | 沿用 074-T7、076-T5 |
| 078-01 报告留存 | 修复 | D | 家族首现 |
| 078-02 价值因子经济定义 | 修复 | G | 家族首现 |
| 078-03 动态证券池评价 | 修复 | A | 家族首现 |
| 078-04 延迟执行窗尾 | 修复 | 单例 | |
| 078-05 夜链版本交接 | 修复 | 单例 | 链前同形 local-043 env 陈旧 |
| 078-06 失败回执与 CLI | 修复 | C | 复发 |
| 078-07 ETF 错标与静默缩池 | 修复 | B | 复发 |
| 078-08 ETF 份额修订与补洞 | 修复 | B | 复发 |
| 078-09 恢复队列隔离 | 修复 | 单例 | 链前同形 local-019/031 |
| 078-10 评价诊断、模型标签 | 修复 | H | 链前同形：2026-11-20 ±∞ 计入覆盖 |
| 078-11 摄取必需键 | 修复 | F | 链前同形 #529、#434；未做根因重构 |
| 078-12 工作站备份恢复 | 修复 | J | 家族首现 |
| 078-13 Fuyao 配股价值域 | 修复 | H | 复发 |
| 079-01 池外数据改变因子决策时点 | 修复 | A | 复发 |
| 079-02 动态池退出观察缺失 | 修复 | A | 复发（证据生产者缺失） |
| 079-03 回测登记中断 | 修复 | D | 复发 |
| 079-04 换根恢复报告读旧位置 | 修复 | D（兼 J） | 复发 |
| 079-05 收盘提交后回执前中断 | 修复 | C | 复发 |
| 079-06 来源总览响应与错误状态 | 修复 | E | 复发（局部优化） |
| 079-07 覆盖分母漏计整行 | 修复 | A | 复发 |
| 079-08 分页取全量产物索引 | 修复 | E | 复发 |
| 080-A1 派生因子资格 | 修复 | A | 复发（081 再现入池反例） |
| 080-A2 固定池横截面与标签时钟 | 修复 | A | 复发 |
| 080-A3 治理成员读取时点 | 修复 | A | 复发（081 发现全市场池误拒） |
| 080-A4 自动与按需复用资格 | 修复 | A | 复发 |
| 080-A5 分母容量 | 修复 | E | 复发 |
| 080-B2 摄取与修订回归 | 回归（含修复） | M | NAV 修订留存在此实施 |
| 080-B4 ETF 份额市场补偿 | 修复 | B | 复发（081 别名折叠） |
| 080-B6 财务值级与 E/P | 修复 | G | 复发 |
| 080-C4 CLI 与收盘共享恢复 | 修复 | C | 复发 |
| 080-C5 回测接管 | 修复 | D | 复发（081 HTTP 入口） |
| 080-C6 有效回退 | 修复 | J | 复发；正式验收由用户取消 |
| 080-C7 截止告警 | 修复 | C | 复发 |
| 080-D3 来源交互与空间 | 修复 | E | 复发（081 根因） |
| 080-E1 报告读回（081 实施） | 修复 | D | 复发（坏件静默换基准） |
| 080-B1 / B3 / B5 / C1 / C2 / C3 / D1 / D2 / E2~E7 / F1~F6 | 取证、回归、用途、暂缓 | — | 20 项，不计入缺陷修复 |

小计：缺陷修复类 44 项（076 五、077 四、078 十三、079 八、080 十四），其中链内同族复发 29 项。44 项里含延后实施的 076-T5 与在回归项中完成的 080-B2。其余 23 项为取证、用途或暂缓。
