# local-231 · Post-`Z6` 终审余项全量清零与 PIT 隔离闭合：修复两处 `QueryClock` 残余漏口、移除三处已完成切版过渡钩子、清剿 16 个二阶孤立模块与模糊辅助模块分词封口

- 本地 ID：`local-231`
- 状态：`in-progress`（**`S1` 已由 PR #157 合入 `main@539480de1`**；原 `S2` 中 7 个模糊辅助模块正名与 `package_hygiene.py` `[_-]+` 分词门禁已由 PR #159 合入 `main@9508c5967`；剩余 `purge-legacy-backtest-runs` / `purge_legacy_runs` 拆除与 `"Markets v2"` 文档字符串擦净已统一并入跟跑前终审封板票 **[local-232](local-232.md)** 批次 `F3` 一并执行核销，不再单独拆发碎片 PR）
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：无（承接已核销的 `local-228` `Z1 → Z6` 合入 `main@0c0ab13f9` 并完成 Mac mini `:8100` 切版后的全栈二次穿透审计与独立 `correctness-review` 终审发现）
- 权威规范：[领域词汇表](../../../CONTEXT.md) · [分层、模块化、命名与抽象层级规范](../../architecture/boundaries-and-abstraction-standards.md) · [全栈命名、Schema、API 与深模块规范](../../architecture/naming-schema-and-api-standards.md) · [架构快速参考](../../architecture/agent-context-pack.md) · [ADR 0020](../../adr/0020-point-in-time-by-business-time-only.md) · [ADR 0021](../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [ADR 0024](../../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)
- 关联：`local-228`（`Z1 → Z6` 已合入 `main@0c0ab13f9` 并已核销退出工作树） · [`local-227`](local-227.md)（`C1 → C5` 已全部合入 `main@78caa5f52` 并完成 `:8100` `v9` 切版） · [`local-232`](local-232.md)（承接本票 `S2` 剩余 4 文件收尾项，随 `F3` 合入一并核销退出工作树）
- Blocked by：无（`S1` 与 `local-227` `C1–C5` 均已合入 `main`）
- 创建于 2026-12-25，更新于 2026-12-26（`S1` 已合入 `main@539480de1`，7 个模糊辅助模块正名与分词门禁已随 PR #159 合入 `main@9508c5967`，剩余 `S2` 4 文件已并入 [`local-232`](local-232.md) `F3` 一并收口核销）。
- GitHub 同步：无

---

## Problem Statement

在 `local-228`（`Z1 → Z6`）、`local-229`（`V0 → V5`）与 `local-230`（`B1 → B4`）全部合入 `main@0c0ab13f9` 并完成常开 Mac mini `:8100` 实盘切版后，全仓已累计净削减 `76,391` 行历史包袱与兼容代码，五大质量门历史棘轮全部归零。然而，对 `0c0ab13f9` 执行全栈二次穿透式 AST 可达性复扫与同模型独立 `correctness-review` 终审后，确认仍存在四项必须在 `v0.1.0` 封板前彻底闭合的精准残余问题：

1. **两处核心量化路径存在已证实的 `QueryClock` PIT 时相泄漏与成本覆盖丢失**：
   - **隔离内存 Track 2 回测入口忽略时相与自定义成本**：供进程外只读 `ResearchClient` 与漂移核验调用的无副作用隔离回测入口在解析请求时忽略了调用方传入的业务时相（`PRE_OPEN` / `POST_CLOSE`）与自定义交易成本配置，硬编码使用 `POST_CLOSE` 时钟、当日截止日以及策略默认滑点/费率，导致在 `PRE_OPEN(D)` 时点发起隔离回测时会前视泄漏 `D` 日当天行情与 `D` 日盘后才披露的财务/公司行为，且与常规持久化 Track 2 回测入口产生行为分叉；
   - **ETF 轮动份额资金流与零滞后净值未做统一时钟门控**：下沉至特征层的 ETF 轮动指标计算函数虽在计算滞后折溢价时传入了 `QueryClock`，但在统计近 5 日基金份额变动、近 5 日资金净流入以及 `nav_lag_days == 0` 的当日折溢价兜底分支时，直接遍历了未经业务时钟过滤的原始 `nav_history` 尾部记录，一旦传入序列包含尚未到达披露时相（如 `PRE_OPEN(D)` 下的 `D-1` 晚间或 `D` 日记录）的净值行，即会发生份额流向未来穿透与净值日期错配。

2. **`Z3–Z5` 为保障本机 `:8100` 平滑切版植入的 3 处一次性过渡钩子已完成历史使命，且本身携带事务/备份隐患**：
   - `workstation` 启动与执行账本初始化路径中各保留了一份用于升级前 `Z4` `v8` `ledger_event.ticker` 生成列的原地重建钩子，不仅违反单一权威规则（两处重复 DDL），且在 `BEGIN IMMEDIATE` 手动事务内调用了会触发 Python `sqlite3` 隐式提交的脚本执行接口，异常中断时存在锁丢失与残留临时重建表的隐患；
   - `reference` 主档存储保留了面向前 `Z5` `v3` 数据库动态补齐 `par_value` 列的钩子及缺列查询兜底分支，其备份步骤在 WAL 模式下直接复制主文件而未走一致性在线备份接口；
   - 运维命令集与策略回测运行存储保留了面向 `G2` 一次性归档清空 47 条历史回测记录的清理命令与方法，其归档文件名仅精确到秒，同秒重试存在覆写原归档快照的隐患。鉴于本机 `:8100` 实盘三库与 47 条旧回测记录均已于 `0c0ab13f9` 切版时升级清理完毕，继续保留这 3 处一次性切版垫片已无任何收益。

3. **`Z3–Z6` 拆除上层旧回测构建器与旧湖加载器后，新裸露出 16 个零生产消费的二阶孤立后端模块与 1 个失效基准脚本（合计 `4,103` 行）**：
   - 旧版因子评估编排子包与旧因子信号契约、旧盘后协调器四文件链、旧组合构造流程、旧数据集版本校验契约、数据层旧市场停复牌状态服务与重复代码格式化器、风险层旧尾部压力独立分析模块（及其唯一调用方——面向已退役 R4 v3 投影的手动基准脚本）、回测层旧成交参与率辅助模块以及策略层旧生产表达式守卫，在上层旧调用栈被 `Z3–Z6` 拔除后已退化为 **0 生产调用**的二阶死代码。

4. **`package_hygiene` 模糊辅助模块门禁存在前导下划线与复合词盲区**：
   - 现行模糊命名检查仅对完整文件名与目录名做全等匹配（`tok in {"helpers", "utils", "common"}`），未能拦截带前导下划线（如 `_helpers.py`、`_utils.py`、`_common.py`）或复合后缀（如 `_lake_helpers.py`、`artifact_utils.py`、`_factor_common.py`）的模糊工具袋模块，全仓生产源码中仍残留 7 个此类活跃文件（外加 1 个位于待删死子包内的 `_helpers.py`）。

---

## Solution

在**不阻塞、不干扰正在独立工作树推进的 `local-227` `C1`** 前提下，严格按文件修改域正交性拆分为 **`S1 → S2` 两个零冲突原子 PR 批次**，一次性闭合全部终审发现：

1. **批次 `S1`（与 `local-227` `C1` 100% 物理文件零交集 · 可立即并行实施合入）**：
   - **闭合两处 PIT 与隔离回测语义漏口**：令无副作用隔离 Track 2 回测入口复用与常规持久化 Track 2 完全同一套业务时钟截止日解析函数（`PRE_OPEN(D)` 严格截断至前一开市日收盘）与自定义 `cost_config` 覆盖组装逻辑；令 ETF 轮动指标计算在入口处一次性按 `QueryClock` 过滤可见 `nav_history`，并将 `nav_lag_days == 0` 下的 `unit_nav` 严格绑定至已校验的 `nav_as_of_date` 记录；
   - **彻底移除两处已完成切版的存储升库过渡钩子**：按维护者“一并删除”裁决，直接删除 `workstation` 与 `execution` 中的 `ledger_event.ticker` 生成列原地重建钩子（消除双份 DDL 与隐式提交隐患，提前为 `local-227` `C2.3` `workstation v8 → v9` 净化存储初始化入口），直接删除 `reference` 中的 `par_value` 动态补列钩子与缺列读取兜底分支；
   - **秒删全部 16 个二阶孤立 Python 生产模块、1 个旧 R4 基准脚本及对应孤立单测**，同步清理模块依赖清单中的对应声明，同时明确保护仍由回测详情页与标的看图页消费的前端 `ObjectHubLayout` 及进程外只读 `ResearchClient`。

2. **批次 `S2`（紧随 `local-227` `C1` 合入 `main` 后、`C2` 启动前实施的轻量封口 PR）**：
   - **彻底移除第 3 处一次性切版清理链路**：在 `C1.6` 回测检索与报告可用性改造合入后，无冲突删除已完成历史使命的旧回测记录批量清理 CLI 子命令及应用层/策略存储层对应的 `purge_legacy_runs` 方法；
   - **正名剩余 7 个下划线/复合模糊辅助模块并封死门禁盲区**：将全仓最后 7 个含 `helpers / utils / common` 词元的活跃生产模块全部按明确领域职责正名，并将包卫生门禁升级为对目录名与模块 stem 按下划线/连字符分词后零容忍拦截 `helpers / utils / common`；顺手擦净查询门面顶部残留的旧版 `"Markets v2"` 文档字符串，复核 `tooling/` 功能硬冻结边界。

---

## User Stories

1. 作为使用 `ResearchClient.backtest_track2` 在盘前（`PRE_OPEN`）开展策略漂移核验与样本外复算的量化研究者，我希望无副作用隔离 Track 2 回测与常规持久化 Track 2 回测严格遵守完全一致的 `QueryClock(as_of_date, phase)` 截止日与自定义佣金/滑点配置，以便盘前隔离回测绝不偷看当日未收盘 K 线与盘后公告，且两套入口在相同输入下产出逐日零偏差的净值与成交。
2. 作为在盘前（`PRE_OPEN`）与盘后（`POST_CLOSE`）切换业务时钟查看市场全景 ETF 轮动榜的交易者，我希望 ETF 近 5 日份额变化、近 5 日资金净流入及当日折溢价全部严格受同一 `QueryClock` 可见性规则门控，以便尚未到达披露时点的未来基金份额与净值绝不会混入历史截面（同时为 `local-227` `C2.4` 的跨页双时点核验提供坚实的底层纯函数保障）。
3. 作为已完成常开 Mac mini `:8100` `0c0ab13f9` 实盘切版的维护者，我希望彻底删除 `workstation`、`execution`、`reference` 与运维命令中仅服务于 `Z3–Z5` 一次性切版升库和旧回测清空的 3 处临时过渡钩子，以便消除隐式事务提交、WAL 裸文件拷贝和同秒归档覆写风险，让三套 SQLite 回归 100% 纯粹的单步 `STRICT` 基线契约。
4. 作为维护单轨精简量化代码库的架构师，我希望在 `Z3–Z6` 拔除上层旧栈后顺势清理全部 16 个已无任何生产消费者的二阶孤立 Python 模块与失效的 R4 历史基准脚本，同时精确保留仍在服役的前端详情页壳层布局 `ObjectHubLayout` 与进程外 `ResearchClient`，使每一行留存代码都有明确的真实业务消费者。
5. 作为用机器门禁防止“万金油工具袋”回潮的架构负责人，我希望将全仓仅存的 7 个前导下划线或复合词形式的 `_helpers / _utils / _common` 模块全部按真实领域概念正名，并把包卫生门禁升级为分词级零容忍拦截，彻底堵死通过加下划线前缀绕过命名门禁的漏洞。
6. 作为正在并行推进 `local-227` 终局产品收口的研发负责人，我希望本次终审收口按文件修改域拆分为与 `C1` 零交集的 `S1` 和紧接 `C1` 合入后的 `S2`，以便既不打断正在运行的 `C1` 工作流、零合并冲突，又能在 `C2` 启动前把干净无隐患的存储与市场特征基线交接给 `C2`。

---

## Implementation Decisions

### 1. 隔离内存 Track 2 回测与持久化 Track 2 回测的业务时钟及成本完全同源（`S1`）

- **单一时钟与成本解析权威**：
  - 无副作用隔离 Track 2 回测入口不得自行拼装 `QueryClock.post_close(...)` 或直接取 `min(end_date, effective_as_of)`，必须无条件复用常规持久化 Track 2 回测已验证的业务时钟截止日解析原语：当请求时相为 `PRE_OPEN(D)` 时，有效行情截止日严格回退至 `< D` 的最近一个开市交易日，且 `QueryClock` 保持 `(D, PRE_OPEN)` 以阻断 `D` 日盘后才可知的公告与事件；当有效截止日早于 `start_date` 时明确抛出命令参数错误；
  - 隔离 Track 2 回测构建模拟环境时必须原样透传请求携带的 `cost_config` 覆盖项（佣金率、最低佣金、滑点基点等），未传时才回退至 `StrategySpec.execution` 默认配置，确保隔离回测与持久化回测在同输入下的执行配置 100% 同构。
- **实例化验收规范（`spec-by-example` · 规则 E1）**：
  - **主实例**：固定同一 5 积木 `StrategySpec`、区间 `2026-06-01..2026-06-10`（其中 `2026-06-10` 为开市日且存在触发调仓的当日行情与盘后分红/公告），传入 `as_of_date = 2026-06-10, phase = PRE_OPEN` 与非默认 `cost_config`（如双倍滑点与自定义佣金），分别调用无副作用隔离 Track 2 回测与常规持久化 Track 2 回测：两者产出的有效截止日均为 `2026-06-09`、均不包含 `2026-06-10` 当日行情与盘后公告、实际扣除的佣金与滑点均遵循自定义 `cost_config`，且逐日净值序列与成交记录 **100% 精确相等**，同时隔离回测在 `workstation.sqlite` 中写入 `0` 条运行记录与 `0` 条 DSR 试验去重记录。
  - **相邻边界**：保持其余输入完全不变，仅将 `phase` 从 `PRE_OPEN` 切换为 `POST_CLOSE`（仍在 `as_of_date = 2026-06-10`）：两次回测同步纳入 `2026-06-10` 收盘信息，净值序列随当日调仓/估值发生可观察变化且两入口依然逐日一致；若传入 `start_date = 2026-06-10, end_date = 2026-06-10, as_of_date = 2026-06-10, phase = PRE_OPEN`（盘前截止回退后无可用样本区间），确定性拒绝并抛出明确业务命令错误。
  - **不变量**：在 `QueryClock(D, PRE_OPEN)` 下，向数据湖追加或篡改 `>= D` 的收盘价或 `POST_CLOSE(D)` 才可见的事件记录，隔离 Track 2 回测与持久化 Track 2 回测的输出净值与成交明细均保持字节级不变。

### 2. ETF 轮动指标全字段 `QueryClock` 入口统一门控（`S1`）

- **入口一次性可见性过滤与同日净值精确配对**：
  - ETF 轮动单项指标纯函数在入口处必须先用统一的净值行业务时钟可见性谓词过滤 `nav_history`，生成唯一的 `visible_nav_history`；后续近 5 日份额变动（`share_change_5d`）、近 5 日资金净流入（`net_flow_5d_cny`）、滞后折溢价（`lagged_premium_rate`）与零滞后当日折溢价（`nav_premium_rate`）**只能消费 `visible_nav_history`**，严禁任何分支绕回读取未过滤的原始 `nav_history`；
  - 当 `nav_lag_days == 0` 且需按 `nav_as_of_date == trade_date` 计算当日折溢价时，必须从 `visible_nav_history` 中按日期精确匹配 `nav_as_of_date` 对应的有效 `unit_nav`（若存在同日修正行取可见的最新一条），不得盲目假设列表末尾元素即为对应交易日净值。
- **实例化验收规范（`spec-by-example` · 规则 E2）**：
  - **主实例**：给定某境内宽基 ETF（`nav_lag_days = 0`）截至 `2026-12-22` 的历史行情与净值序列，并注入一条业务披露时点仅在 `2026-12-23 POST_CLOSE` 才可见的 `2026-12-23` 大额申购份额与净值行；在 `QueryClock(2026-12-23, PRE_OPEN)` 下计算该 ETF 轮动指标：输出 `trade_date = 2026-12-22`、`nav_as_of_date = 2026-12-22`，且 `share_change_5d`、`net_flow_5d_cny` 与 `nav_premium_rate` 完全排除该条未到披露时点的 `12-23` 记录。
  - **相邻边界**：固定同一输入数据集，将时钟推进至 `QueryClock(2026-12-23, POST_CLOSE)`（且 `12-23` 收盘行情已可见）：该条 `12-23` 份额与净值合法进入可见集，近 5 日份额变化、资金净流入与当日折溢价同步更新为含 `12-23` 的复算值。
  - **不变量**：对任意给定的 `QueryClock`，在输入 `nav_history` 中任意追加或篡改该时钟不可见的未来净值/份额记录，ETF 轮动输出的全部字段（含动量、份额变化、资金净流入、折溢价与 `nav_as_of_date`）严格恒等不变。

### 3. 三处已完成切版的过渡钩子零兼容彻底拆除（`S1` + `S2`）

- **回归纯粹的单步基线 Schema 契约**：
  - **移除 `ledger_event.ticker` 原地重建钩子（`S1`）**：从工作站存储初始化与执行域账本 Schema 辅助模块中彻底删除面向前 `Z4` `v8` 数据库的 `ledger_event` 重建 DDL 与检测函数，并移除账本事件日志类初始化时的补列调用；保留账本事件反序列化时仅用于历史 JSON 负载 SHA-256 哈希链保真的只读字段名识别逻辑（不执行任何 DDL）；
  - **移除 `reference.instrument.par_value` 动态补列钩子与缺列查询兜底（`S1`）**：删除主档存储初始化时的 `ALTER TABLE instrument ADD COLUMN par_value` 补列回填函数及裸文件拷贝逻辑，同时删除主档内存快照加载与分页查询中的 `PRAGMA table_info(instrument)` 缺列分支，直接按权威 `reference_schema.sql`（`user_version = 3` 必含 `par_value` 列）执行确定性 SQL 查询；
  - **移除 `G2` 旧回测记录一次性清理命令与存储方法（`S2`）**：在 `local-227` `C1` 合入后，删除运维 CLI 中的 `purge-legacy-backtest-runs` 子命令以及回测取消处理器、策略运行服务与 SQLite 策略运行存储中的 `purge_legacy_runs` 方法。
- **实例化验收规范（`spec-by-example` · 规则 E3）**：
  - **主实例**：在空目录初始化三套 SQLite 或重新打开现行 `0c0ab13f9` 实盘结构的三库（`user_version = 8 / 3 / 2`）：全程执行 `0` 条 `ALTER TABLE`、`0` 条临时表重建 DDL、生成 `0` 个 `.pre_par_value.bak` 或 `v8_to_v8` 备份文件；紫金矿业（`0.1`）、洛阳钼业（`0.2`）与普通 A 股（`1.0`）面值读写及 `DataLakeDoctor` 检查 100% 正常。
  - **相邻边界**：在 `S2` 完成后调用已退役的 `ditto ops purge-legacy-backtest-runs`，CLI 立即以未知子命令非零退出码拒绝执行；`ditto ops deploy-macos`、`reset-trial-counters` 等长期运维命令保持完好。
  - **不变量**：工作站 `v8 → v9` 前向单步在线备份与迁移能力（供下游 `local-227` `C2.3` 使用）以及 `WorkstationBackupService` `core` 热备归档恢复 100% 保持绿灯。

### 4. 二阶孤立死模块清剿与模糊辅助命名分词级封口（`S1` + `S2`）

- **二阶死代码精确清剿边界（`S1`）**：
  - 凡在 `Z3–Z6` 拆除旧回测构建器、旧湖加载器与旧盘后编排器后在全仓四大生产入口及 `ResearchClient` 传递闭包中均已达到 **0 生产引用** 的 16 个后端模块，连同唯一引用旧风险分析模块的已退役 R4 v3 基准脚本及对应孤立单元测试一并物理删除，并同步移除模块依赖配置中的失效条目；
  - **显式保护边界**：经符号级全树核验，前端壳层导出的 `ObjectHubLayout` 仍被回测详情页与标的中心页经 `@/features/shell` 正式消费，进程外 `ResearchClient` 为有意暴露的只读研究 SDK，二者均属活跃资产，严禁误删。
- **模糊辅助命名门禁分词级加固（`S2`）**：
  - 将全仓仅存的 7 个带前导下划线或复合词形式的 `helpers / utils / common` 生产模块全部按其真实承载的领域概念重命名（例如：路由层因子错误映射、模型层 ISO 日期校验解析、查询层数据湖帧转换与回测产物读取、采集层通用拉取原语、Tushare 帧类型规整、表达式代码生成原语）；
  - 升级包卫生门禁的模糊命名检查：将每个生产源码目录名与 Python 模块 stem 按下划线/连字符拆分为词元集合，**只要任一词元命中 `{"helpers", "utils", "common"}` 即判定违规阻断**，彻底封死 `_helpers.py`、`_utils.py`、`_common.py` 及 `*_helpers.py` / `*_utils.py` / `*_common.py` 等一切变体。
- **实例化验收规范（`spec-by-example` · 规则 E4）**：
  - **主实例**：执行全栈架构与包卫生检查，全仓生产源码树中 `helpers / utils / common` 词元命中数为 **`0`**；导入任意已删的 16 个二阶死模块立即抛出 `ModuleNotFoundError`；回测详情页与标的中心页正常渲染 `ObjectHubLayout`。
  - **相邻边界**：在任意生产包内新建 `_helpers.py`、`_utils.py`、`_common.py` 或 `foo_helpers.py` / `bar_utils.py` / `baz_common.py`，包卫生门禁均立即以非零退出码精准报错拦截；而在 `tests/` 测试树内保留测试夹具辅助文件不受影响。
  - **不变量**：`tach` 依赖图零悬空模块、零循环依赖，OpenAPI `v1.json` 与前端构建产物保持零契约破坏，`tooling/` 不新增任何自定义编排子系统。

---

## Testing Decisions

- **好测试的标准**：坚持在既有最高公开接缝验证外部可观察的业务不变量与拒绝语义（同参跨入口净值一致性、未来哨兵注入前后的输出恒等性、数据库打开与备份恢复后的零 DDL / 完整性断言、包卫生门禁对正反例文件名的拦截结果），删除仅测试已退役死模块与一次性切版钩子的孤立测试，不写绑定内部私有实现细节的白盒断言。
- **完全复用 3 处既有最高层验证接缝（零新增测试框架）**：
  1. **策略 Track 2 双入口与市场特征 `QueryClock` PIT 哨兵接缝（`task pit` + 对应包单测/集成测试）**：
     - 在策略回测测试套件中验证 `PRE_OPEN` 与 `POST_CLOSE` 双时相及自定义 `cost_config` 下，无副作用隔离 Track 2 回测与常规持久化 Track 2 回测的截止日、费用扣减、逐日净值序列 100% 一致，且未来行情/盘后公告哨兵零泄漏；
     - 在市场特征测试套件中验证 `QueryClock(D, PRE_OPEN)` 与 `QueryClock(D, POST_CLOSE)` 下 ETF 轮动指标对未到披露时点 `nav_history` 尾部记录的严格屏蔽，以及 `nav_lag_days == 0` 同日净值按 `nav_as_of_date` 的精确绑定。
  2. **三套 SQLite 纯净基线建库、重开与 `v8 → v9` 前向兼容集成接缝**：
     - 在既有三库基线集成测试中移除针对前 `Z4` `ledger_event` 原地重建、前 `Z5` `par_value` 原地补列及 `purge-legacy-backtest-runs` 的旧过渡用例，保留并强化空库单步 65 张 `STRICT` 表零 `ALTER/DROP`、现行 `8 / 3 / 2` 版本 `NOOP_READY` 零 DDL、`WorkstationBackupService` `core` 热备恢复以及 `v8 → v9` 在线备份升级回归测试。
  3. **全栈静态架构边界与包卫生门禁接缝（`task arch-check` + `task harness-check`）**：
     - 在 `tooling/quality/tests/` 中增补前导下划线（`_helpers.py` / `_utils.py` / `_common.py`）与复合词（`*_helpers.py` / `*_utils.py` / `*_common.py`）违规命名的正反例测试，验证全仓生产树零违规通过且 `tach` 模块图 100% 闭合。

---

## Out of Scope

- **不干扰、不阻塞正在独立工作树推进的 `local-227`（`C1 → C5`）业务与视觉改造**：`S1` 严禁触碰 `local-227` `C1` 正在修改的信号执行计划、信号否决、批量资金试算、回测运行分页检索/四态比较及深度复盘文件；任何界面字阶、首屏几何、研究草稿 `v8 → v9` 业务迁移与 `D1` 市场环境阈值继续完全由 [`local-227`](local-227.md) 负责。
- **严守 `tooling/` 硬冻结与个人量化反过度设计红线**：除在 `package_hygiene.py` 将模糊模块名匹配收紧约 5 行分词逻辑外，严禁在 `tooling/` 中新增任何脚本、缓存层或守护规则；严禁新增任何第三方依赖；严禁修改 OpenAPI `/api/v1` 契约与 SQLite `PRAGMA user_version`（维持 `8 / 3 / 2`）。

---

## Further Notes

### 1. 与并行推进中的 `local-227`（`C1`）零冲突协同执行计划（`S1 → S2`）

鉴于 [`local-227`](local-227.md) `C1` 已在 `/Users/chevy/Desktop/code/ditto-wt-local-227`（分支 `codex/local-227-c1`）启动执行，本票通过精确切分文件作用域消除一切跨工作树冲突与锁竞争（两批次均不触碰 `contracts/`、`pnpm-lock.yaml`、`uv.lock` 与数据库迁移版本号，无需竞争 integrator 单写租约）：

| 批次 | 启动时机与并行关系 | 精确修改范围（文件级清单） | 必跑验证与退场门（Exit Criteria） |
| --- | --- | --- | --- |
| **`S1`** | **已完成（PR #157，`main@539480de1`，2026-12-26）**（基于 `main@0c0ab13f9` 独立工作树 `codex/local-231-s1-pit-and-orphan-purge`，与 `codex/local-227-c1` **100% 物理文件零交集**，工作树与本地分支已核销清理） | **1. 两处 PIT / 执行语义闭合（2 文件）**：<br>• `packages/application/src/ditto_application/processes/strategy/track2_runner.py`（`run_strategy_track2_isolated` 复用 `resolve_backtest_clock_cutoff` + 透传 `request.cost_config`）<br>• `packages/features/src/ditto_features/market_context/etf_rotation.py`（入口统一按 `_nav_row_visible_at_clock` 过滤 `nav_history` + 按 `nav_as_of_date` 精确绑定 `unit_nav`）<br><br>**2. 移除两处已完成切版的存储过渡钩子（5 文件）**：<br>• `apps/backend/src/ditto_apps/registry/infra/workstation_storage.py`（删 `_LEDGER_EVENT_V8_REBUILD_DDL` 与 `_ensure_v8_ledger_event_ticker_column`）<br>• `packages/execution/src/ditto_execution/_schema.py` 与 `storage/sqlite/account_journal.py`（删重复的 `ensure_ledger_event_ticker_generated_column` 及调用）<br>• `packages/data/src/ditto_data/reference/store.py` 与 `reference/_snapshot.py`（删 `_ensure_v3_par_value_column_and_backfill` 及缺 `par_value` 列的 `PRAGMA table_info` 兜底分支）<br>• 同步移除 `apps/backend/tests/integration/storage/test_sqlite_baseline_schema_integration.py` 中对应两条旧升库兼容测试（保留 `par_value` 非有限值校验与覆盖持久化断言）<br><br>**3. 秒删 16 个二阶孤立 Python 生产模块 + 1 个旧基准脚本（预计净减 `~4,100+` 生产/脚本 LOC 及对应孤立单测）**：<br>• `packages/features/src/ditto_features/evaluation/evaluator/{__init__.py, _helpers.py, _orchestrator.py, _report_builder.py}` 及 `factor_signal_spec.py`<br>• `packages/application/src/ditto_application/processes/execution/{eod_coordinator.py, eod_failure.py, signal_package_models.py}` 及 `contracts/execution.py`<br>• `packages/application/src/ditto_application/processes/portfolio/construction.py` 及 `contracts/dataset_inputs.py`<br>• `packages/data/src/ditto_data/services/market_status.py`（同步从 `tach.toml` 移除 `ditto_data.services.market_status`）及 `ticker_format.py`<br>• `packages/risk/src/ditto_risk/analytics.py` 及唯一调用它的旧 R4 脚本 `scripts/benchmarks/portfolio_risk.py`<br>• `packages/backtest/src/ditto_backtest/participation.py`<br>• `packages/strategy/src/ditto_strategy/alpha/production_guard.py` | `task arch-check`、`task pit`、`task verify-push`。<br>**退场门**：<br>① `PRE_OPEN` 隔离 Track 2 与持久化 Track 2 同参净值逐日 `0` 偏差且未来哨兵全绿；<br>② ETF 轮动在 `PRE_OPEN` 下对未披露 `nav_history` 尾部记录 100% 免疫；<br>③ 16 个二阶孤立模块与两处存储过渡钩子 0 残留，`tach` 验证全绿；<br>④ 与 `codex/local-227-c1` `git diff --name-only` 交集为 **`0`**。 |
| **`S2`** | **已并入 [`local-232`](local-232.md) `F3` 收口核销**（`local-227` `C1–C5` 已全部合入；原 7 个模糊辅助模块正名与 `package_hygiene.py` 分词门禁已由 PR #159 `9508c5967` 完成，不再单独拆发碎片 PR） | **剩余项（移除第 3 处一次性切版清理命令与方法 + 旧文档字符串擦净）**：<br>• `apps/backend/src/ditto_apps/cli/commands/ops.py`（删 `purge-legacy-backtest-runs` 命令）<br>• `packages/application/src/ditto_application/commands/backtest.py`（删 `CancelRunHandler.purge_legacy_runs`）<br>• `packages/strategy/src/ditto_strategy/services/strategy_run_service.py` 与 `storage/sqlite/strategy_run_store.py`（删 `purge_legacy_runs`）<br>• 擦净 `packages/application/src/ditto_application/queries/markets.py` 顶部残留的 `"Markets v2"` 旧文档字符串。<br><br>**已由 PR #159（`9508c5967`）先行完成**：<br>• 全部 7 个下划线/复合模糊辅助模块正名与 `tooling/quality/package_hygiene.py` `check_vague_helper_modules` `[_-]+` 分词级零容忍封口。 | `task arch-check`、`task harness-check`、`task verify-push`。<br>**退场门**：<br>① 3 处 `Z3–Z5` 一次性切版过渡钩子 **100% 清零**；<br>② 核销本票并退出工作树。 |

### 2. 对下游 `local-227` `C2 → C5` 的直接增益

- **`S1` 先行合入**后，`local-227` `C2.3` 在编写 `workstation v8 → v9`（`research_study_draft.validation_scope`）迁移与故障恢复演练时，`workstation_storage.py` 已卸除 100 余行 `v8` 内部 `ledger_event` 重建支线，迁移事务边界纯粹无干扰；同时 `C2.4` 在验收 `R06`（`562920.SH` `12-23 PRE_OPEN` vs `12-22 POST_CLOSE` 双时点 ETF 轮动与风险一致性）时，`etf_rotation.py` 底层的全字段 `QueryClock` 门控已提前加固到位。
- **实盘切版安排**：本票不改变任何 SQLite `PRAGMA user_version`（仍为 `8 / 3 / 2`）与 Parquet 湖布局，无需单独停服切版，随 `local-227` 后续里程碑切版一并发布即可。

### 3. 交付与核销回执

#### 2026-12-26 · Batch 1 (`S1`) 已合入（PR #157，`main@539480de1`）

- **交付标识**：[PR #157](https://github.com/Chevy7/ditto/pull/157)（`codex/local-231-s1-pit-and-orphan-purge`，基线 `0c0ab13f9` → 最终 `HEAD 7bd853268` → squash merge `main@539480de1`，merged at `2026-12-25T17:14:08Z` / `2026-12-26 01:14:08 CST`；`49 files changed, 1217 insertions(+), 10361 deletions(-)`，净减 `9,144` 行）。
- **已闭合范围（E1–E4 · `S1`）**：
  - **E1（隔离 Track 2 PIT 与成本对齐）**：`run_strategy_track2_isolated` 复用 `resolve_backtest_clock_cutoff` 与 `cost_config=request.cost_config`；`ResearchWorkspace.backtest_track2` / `backtest_track2` 新增规范 `phase: QueryPhase = "POST_CLOSE"` 与 `cost_config: CostConfig | None = None`。新增 `test_track2_isolated_pit_parity_integration.py`。
  - **E2（ETF 轮动全字段 `QueryClock` 门控与同日 `unit_nav` 绑定）**：`etf_rotation.py` 入口统一按 `QueryClock` 过滤 `history`/`nav_history`，按 `(nav_d, avail_d, idx)` 排序可见 vintage，并将 `nav_lag_days == 0` 下的 `unit_nav` 严格绑定至 `nav_as_of_date`。新增 `test_etf_rotation_pit_unit.py`（含 `PRE_OPEN`/`POST_CLOSE` 边界、延迟 `available_date`、乱序 vintage、`clock=None` 与无日期/混合行覆盖）。
  - **E3（移除两处已完成切版存储过渡钩子）**：删除 `workstation_storage.py` 与 `ditto_execution/_schema.py` 的 `ledger_event.ticker` 重建钩子及调用（保留只读 `ts_code` SHA-256 哈希键兼容识别）；删除 `reference/store.py` 与 `reference/_snapshot.py` 的 `par_value` 动态补列钩子与 `PRAGMA table_info` 兜底分支。更新 `test_sqlite_baseline_schema_integration.py` 与 `test_account_journal_ts_code_unit.py`。
  - **E4（清剿 16 个二阶孤立模块与旧基准脚本）**：删除全部 16 个二阶孤立 Python 模块、`scripts/benchmarks/portfolio_risk.py` 及 11 个孤立测试文件（同步精简 5 个混合测试文件并修剪 `tooling/quality/shard_durations.json` 11 个已删条目）；从 `tach.toml` 移除 `ditto_data.services.market_status` 与 2 条未使用依赖（`171` 模块、`24` `[[interfaces]]`）；更新 `boundaries-and-abstraction-standards.md` 与 `repository-map.md`。
- **审查与验证回执**：
  - **三轴独立审查与增量复审**：对 `0c0ab13f9...fc29ddeff` 并行完成 Spec / Standards / Correctness 三轴只读审查，修复后对 `fc29ddeff..a76593d78` 执行增量复审：**4/4 原发现闭环，0 阻断缺陷，0 新增回归**；GitHub PR #157 `reviewThreads` 为 `0` 未解决。
  - **与 `codex/local-227-c1` 零交集核对**：`comm -12` 输出 `0` 行；OpenAPI `/api/v1`、SQLite `user_version`（`8/3/2`）与锁文件零改动。
  - **本地验证**：`task arch-check`、`task harness-validate`、`task type-all`、`task check-static`、`task pit`、`upfront-serial-integration`、`test-fast`、`golden-snapshot`、`web-scripts-test`、`web-test`、`harness-test`、`marker-dump`、`task tooling-test`（`155/155` Python + `2/2` Node）均通过；`test_etf_rotation_pit_unit.py` `6 passed`。
  - **远端 CI（`7bd853268`）**：`38` 项成功、`3` 项跳过、`0` 项失败——`CI` run `51819457946`（含 `CI gate`）与 `Deep CI` run `51819458012`（含 `Deep CI gate`、4 组 `System E2E`、`Backend capacity`、`Container build`、`Deep Web build`、`Security full`、`CodeQL`）全绿。覆盖率门禁：`backend-line 93.71% (102532/109414)`、`backend-branch 81.69% (23735/29054)`、`backend-critical 95.49% (18047/18899)`、`backend-patch 97.65% (83/85) >= 90.00%`。
- **同步与清理**：
  - 主工作区 `/Users/chevy/Desktop/code/ditto` 已 fast-forward 至 `main@539480de1` 并完成 `uv sync --locked --offline`（`Resolved 118 packages / Checked 114 packages`）；
  - 已移除隔离工作树 `/Users/chevy/Desktop/code/ditto-wt-local-231`、执行 `git worktree prune` 并删除本地分支 `codex/local-231-s1-pit-and-orphan-purge`（`7bd853268`）；
  - `/Users/chevy/Desktop/code/ditto-wt-local-227` 与 `/Users/chevy/.local/share/ditto/releases/*` 保持完好未触碰；
  - 磁盘空间（`df -h /System/Volumes/Data`）：清理前 `154Gi Used / 49Gi Avail (76%)` → 清理后 `153Gi Used / 49Gi Avail (76%)`（释放约 `1 GiB`，`ifree 513M → 515M`）。
- **下一步**：`local-227` `C1–C5` 均已合入 `main`，且原 `S2` 的 7 个模糊辅助模块正名与 `package_hygiene.py` 分词门禁已随 PR #159（`9508c5967`）先行落地；剩余删除 `purge-legacy-backtest-runs` / `purge_legacy_runs` 与擦净 `queries/markets.py` 旧 `"Markets v2"` 文档字符串已统一并入 [`local-232`](local-232.md) `F3` 一并执行并核销本票退出工作树。
