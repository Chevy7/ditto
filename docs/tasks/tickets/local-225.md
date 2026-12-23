# local-225 · Pre-`v0.1.0` 工程封板硬化：清退 `orjson` 单轨 JSON 收口、DSR 试验计数同事务幂等与分层统计、前端开市日历与跨日代际缓存、`workstation` `FULL` 写入耐久及 Mac mini 可验证切版

- 本地 ID：`local-225`
- 状态：`ready-for-agent`
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：无（承接 [Stage S5 · local-216](local-216.md) 之后、签发 `v0.1.0` 并执行“停止基建改造转入纯量化研究”前的终局工程硬化收官票）
- 权威规范：[领域词汇表](../../../CONTEXT.md) · [全栈命名、Schema、API 与深模块规范](../../architecture/naming-schema-and-api-standards.md) · [可观测性规范](../../architecture/observability-standards.md) · [OpenAPI 契约与兼容性](../../../contracts/openapi/README.md) · [ADR 0020](../../adr/0020-point-in-time-by-business-time-only.md) · [ADR 0022](../../adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) · [ADR 0023](../../adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md) · [ADR 0024](../../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)
- 关联：[local-216](local-216.md)（前置 Stage S5 个人实盘决策信任闭环） · `local-221`（已核销，34 表正交湖与三库 `STRICT` 基线） · `local-222`（已核销，摄取 DAG、自愈与 AST 单策略信号门） · `local-223`（已核销，单栈宽事件日志与 Python 依赖纯化） · `local-224`（已核销，跨市场 37 表与实时六组看板） · `local-204`（已核销，39 表多资产与零 DI 研究门面）
- Blocked by：[local-216](local-216.md)（保持单一串行 Frontier：待 `S5A → S5B → S5C` 合入后紧接执行本票 `H1 → H2 → H3` 并签发 `v0.1.0` Tag）
- 创建：2026-12-23 · 更新：2026-12-23
- GitHub 同步：无

---

## Problem Statement

在完成数据湖正交化、单进程同源托管与 V15 17 路由重构后，围绕**常开 Apple Silicon Mac mini 单用户本地量化工作站**的真实日常工作流（`20:30` 复核次日信号 → `09:20` 盘前确认 → 成交记账 → 周末三账户归因与防过拟合研究），实测与全仓静态审计暴露出 5 项直接影响**安全死线、研究统计可信度、屏幕时间/数据一致性与实盘账本物理可恢复性**的收官缺口：

1. **`orjson` 三条未修安全豁免即将到期（`2027-01-10`），且全仓 JSON 编码口径双轨分裂**：
   - 锁文件中的 `orjson` 存在 3 条无干净上游补丁的漏洞豁免，到期后将直接阻断 CI `security-quick` 门禁，且部分外部行情/债券 HTTP 数据源适配器仍直接对供应商响应字节调用 `orjson` 解码；
   - 三账户事件溯源账本与 OpenAPI 契约摘要已使用 Python 标准库 `json`，而其余百余处持久化、内容寻址摘要、宽事件日志与 HTTP 响应混用 `orjson`。在常开 Mac mini 本机实测中，`267 KiB` 大响应使用已安装的 `pydantic_core.to_json` 仅需 `1.10 ms`（标准库 `json` 仅 `3.15 ms`），继续保留 `orjson` 的亚毫秒级微差已无实际产品收益，反而持续制造安全维护税与极小浮点数（`1e-7` vs `1e-07`）序列化双轨隐患。
2. **防过拟合试验计数（DSR）跨恢复/跨进程翻倍、二维参数搜索零去重、滚动验证统计口径错位，且研究 SDK 默认“伪只读”**：
   - 累计试验计数存储在 `workstation` SQLite 库中，但试验去重集合却保存在脱管的本地 JSON 文件与进程内存中（且未纳入 `core` / `full` 热备清单）：备份恢复或双进程执行同一滚动验证后，完全相同的样本外日收益序列因试验次数 $N$ 从 `16` 翻倍至 `32` 而得出截然不同的修正夏普比率（DSR）；
   - 二维参数高原搜索（Parameter Sweep）未接入去重键，同一网格在单进程内重复点击运行即无条件重复累加候选数；滚动验证（Walk-Forward）去重键遗漏步长与隔离窗口参数，且错误地将 $F$ 个滚动折 × $P$ 个参数的短窗口样本内 Sharpe 混入家族全区间候选方差池并按 $F \times P$ 惩罚单条样本外拼接曲线，导致历史越长、滚动折数越多，DSR 反而被人为压垮；
   - 零 DI 研究入口声明为只读，但初始化时实际以可写连接打开三颗 SQLite 数据库并在空目录静默建库，交互式探索存在误写正式试验计数与争抢写锁的风险。
3. **前端 `QueryClock` 步进不识交易所法定长假休市，且长开工作台跨日/代际推进后存在陈旧缓存驻留**：
   - 前端时钟前进/后退仅跳过周六日（4,120 对真实上交所相邻开市日中出现 113 对错位，如 `2026-09-30` 前进误落入国庆休市日 `10-01` 而非 `10-08`）；
   - 常开 Mac mini 浏览器标签页跨交易日或后台波次完成 `lake_generation_id` 推进后，顶栏健康状态已切至新业务日与新代际，但未将有效业务日及数据集代际纳入失效闭环的持续打开图表仍停留在前一日旧结果，直至人工刷新。
4. **RPO=0 账本库写入持久性仍与可重建库共用 `NORMAL`，且短命工作线程退出后遗留 SQLite 连接句柄**：
   - `workstation` 与 `reference` 核心库当前随通用连接池使用 `PRAGMA synchronous = NORMAL`，操作系统崩溃或意外掉电时已确认提交的手工记账仍存在回滚窗口（同机实测单事务 `FULL` 提交中位耗时仅 `0.132 ms`）；
   - 线程本地连接池在一次性短命工作线程退出后仍强引用保留连接对象，缺乏明确的线程退出释放契约。
5. **常开 Mac mini 本机 `launchd` 切版与回退仍依赖手工脚本，缺乏数据水位前置核查与高版本库防盲退保护**：
   - 线上常驻服务曾滞后主干出现 `34 / 37 / 39` 表三态差集；若未先补齐新增 `C1` 核心表水位即切版会立即触发健康告警，而软链回退旧程序若撞上已升级 `PRAGMA user_version` 的新数据库则会因迁移器拒绝高版本库而启动失败。

---

## Solution

坚持**个人常开 Mac mini 本地量化工作站**极简定位，**零新增第三方生产依赖（直接生产依赖由 `26` 项净减至 `25` 项，`osv-scanner.toml` 漏洞豁免清零至 `0` 条）**，维持全仓 `90%` 覆盖率红线，按 **3 个正交原子 PR 批次（`H1 → H2 → H3`）** 完成 `v0.1.0` 首发前全部可信度与可恢复性硬化：

1. **批次 `H1`（清退 `orjson`，统一 `pydantic_core.to_json` + 标准库 `json` 单轨序列化并清零 OSV 豁免）**：卸载 `orjson`；FastAPI 默认 JSON 响应渲染切换至 Pydantic v2 已内置的 Rust `pydantic_core.to_json`，内部持久化、规范化内容摘要、CLI 输出与结构化日志统一收口至标准库 `json` 规范原语；核验存量内容寻址记录零摘要冲突，并以静态门禁永久封禁 `orjson` 回潮。
2. **批次 `H2`（DSR 试验计数同事务幂等、分层统计口径校准与研究 SDK 真只读隔离）**：`workstation` SQLite 顺序升至 `v8`，新增 `strategy_trial_dedup`（`STRICT, WITHOUT ROWID`）与 `strategy_trial_counter` 同事务原子提交并随 `core` 热备一致恢复，退役脱管去重 JSON 文件；补齐二维参数搜索逐格点幂等去重与滚动验证完整设计指纹，确立“数据修补/重试不计新试验、Walk-Forward 元策略独立计次不混短窗样本内方差池”的统计口径，支持封板前留快照审计归零；为研究 SDK 提供默认不建库、不迁移、不暴露写接口的真只读模式。
3. **批次 `H3`（前端交易所开市日历与跨日代际缓存闭环、RPO=0 库 `FULL` 写入耐久、Mac mini 可验证切版及 `v0.1.0` 封板终验）**：前端 `QueryClock` 绑定 `reference` 真实开市日历并打通跨日/数据集代际精确缓存失效；连接池支持按库注入并回读校验 `PRAGMA synchronous = FULL`（覆盖 `workstation` 与 `reference` 所有写入口，可重建的 `lake_catalog` 保持 `NORMAL`）及短命线程连接确定性释放；交付常开 Mac mini 可验证候选切版与数据库版本兼容守卫，完成本机 39 表 + 17 路由终验与 `v0.1.0` 封板签发准备。

---

## User Stories

1. 作为个人量化系统维护者，我希望彻底卸载 `orjson` 并复用已安装的 `pydantic_core.to_json` 与标准库 `json`，以便在零感知性能差异下将生产依赖减至 25 项并永久清零 `osv-scanner.toml` 中的全部安全漏洞豁免。
2. 作为个人量化系统维护者，我希望外部行情、宏观与债券数据源的 HTTP JSON 响应全部通过内存安全的标准库解码器解析，以便消除外部供应商返回异常载荷触发底层解析器漏洞的风险。
3. 作为个人量化投资者，我希望切换 JSON 编码器后已有账本事件、策略规范、信号包、研究判断、次日计划与复盘记录的内容哈希和可读性保持完好，以便历史资产零损延续。
4. 作为个人量化维护者，我希望静态 Lint 与包卫生门禁自动拦截任何新引入的 `orjson` 导入，以便防止多 Agent 协作时旧依赖回潮。
5. 作为量化策略研究者，我希望同一次极速初筛、二维参数搜索、滚动验证或写实回测在页面重试、服务重启、跨子进程执行或从 `core`/`full` 备份恢复后都严格只计一次统计试验，以便修正夏普比率（DSR）不会随运行环境改变而失真。
6. 作为量化策略研究者，我希望在二维参数高原热图上反复查看或重跑同一组参数网格时不会每次点击都把 25 个格点重复累加进试验总数，且微调部分网格范围时只对新增未测试过的参数候选计增量，以便防过拟合惩罚真实反映我的实际搜索广度。
7. 作为量化策略研究者，我希望修改滚动验证（Walk-Forward）的滚动步长、Purge/Embargo 隔离天数或扩展/滚动窗口模式时系统能准确识别为不同的验证设计，而不会误判为完全相同的历史试验。
8. 作为量化策略研究者，我希望滚动验证的样本外拼接净值按“元策略验证设计”独立评估试验次数，而不把折内短窗口样本内训练 Sharpe 混入全区间候选策略方差池或乘以滚动折数 $F$，以便更长的样本外历史验证不会被反常地施加更重的多重检验惩罚。
9. 作为量化策略研究者，我希望当上游数据湖发生空洞自愈或财报重述后，在相同策略假设与业务区间上重跑复核时不递增主观调参试验计数，以便区分“客观数据修补复核”与“人为搜寻新参数”。
10. 作为个人量化投资者，我希望在 `v0.1.0` 正式封板前能对开发测试期累积的旧口径试验计数执行一次留存归档快照后的显式归零，以便实盘研究阶段从干净、可解释的统计基线起算。
11. 作为使用 DuckDB 或外部脚本（及按需 `marimo`）核对策略的研究者，我希望默认打开的研究 SDK 严格以只读方式访问三颗 SQLite 库与 Parquet 数据湖（绝不在空目录静默建库、不触发迁移、不改写正式试验计数），以便安全开展交互式探索与交叉复核。
12. 作为需要从外部脚本注册自定义因子或外部 Alpha 信号的研究者，我希望仅在显式开启可写研究会话时才开放持久化写入入口，以便读写职责边界清晰可控。
13. 作为每日复盘与盘前核对的操作者，我希望顶栏 `QueryClock` 的前一交易日/后一交易日按钮、键盘快捷键与命令面板严格沿交易所真实开市日历跳转（自动跨过国庆、春节等法定长假休市日），并在触达实时上界或日历边界时禁用且给出中文说明，以便不再误入休市空日。
14. 作为使用常开 Mac mini 保持浏览器工作台跨夜常驻的操作者，我希望当后台波次完成摄取使业务日或相关数据集 `lake_generation_id` 推进时，当前打开的市场、今日、信号与组合视图能按依赖自动失效刷新，以便顶栏显示“已更新”时屏幕图表与数据代际严格一致。
15. 作为常驻工作台使用者，我希望某张低优辅助表更新代际时不会触发无关页面全站重拉，且当网络或后端刷新失败时界面保留上一次有效数据及其真实业务日期并明确提示刷新失败，以便兼顾低噪稳定与口径诚实。
16. 作为维护真实资金账本的投资者，我希望承载手工账本与主档身份的 `workstation` 和 `reference` 数据库在每一条可写连接（含手工录入、交割单导入、后台任务与运维 CLI）上均强制生效并校验 `PRAGMA synchronous = FULL`，以便遭遇意外掉电或系统崩溃时已确认记账不回滚丢失。
17. 作为常开 Mac mini 运维者，我希望短命后台线程在结束工作时确定性关闭其借用的 SQLite 连接句柄，且可重建的 `lake_catalog` 库继续保持 `NORMAL` 同步级别，以便长稳运行句柄水位恒定且不影响四波次摄取吞吐。
18. 作为常开 Mac mini 运维者，我希望通过一条可重复的本机发布命令完成候选版本核验、新增数据湖表水位前置检查、配置同步、`core` 热备、数据库 `user_version` 兼容性检查、常驻服务切换与单调度心跳确认，以便告别易出错的手工 `sed` 切版。
19. 作为常开 Mac mini 运维者，我希望当新版本已升级 SQLite `user_version` 或写入新账务后，回退工具能自动阻止向无法读取新库的旧版二进制盲目切回并给出明确恢复指引，以便在任何升级异常下优先保护新增账本数据不被损坏或误判。
20. 作为个人全栈量化投资者，我希望在本地变更验证阶段就能直接看到补丁未覆盖的具体代码分支位置，以便在维持全仓 `90%` 覆盖率硬标准的同时减少 PR 远端补测往返。

---

## Implementation Decisions

### 1. JSON 序列化单轨收口与 `orjson` 彻底清退（`H1`）

- **依赖与安全清零**：从项目生产依赖移除 `orjson` 并刷新三平台环境锁，清空 `osv-scanner.toml` 中全部 3 条 `orjson` 限时豁免条目，达成全仓零已知漏洞豁免。
- **双层职责分工（零新增第三方包）**：
  - **HTTP 响应传输边界**：后端 ASGI 默认 JSON 响应渲染器切换为调用 Pydantic v2 已内置的 `pydantic_core.to_json`（UTF-8 字节直出，保持契约响应结构与状态码 100% 不变）；
  - **内部规范化、持久化、日志与外部解码**：在平台基础层提供统一的轻量标准库 `json` 编解码原语，默认固定 `ensure_ascii=False` 与紧凑分隔符 `(",", ":")`（格式化输出选项对应 `indent=2`，排序摘要选项对应 `sort_keys=True`），显式处理 `dataclass`、带时区 `datetime`（统一规范化为 UTC `Z` 后缀）与非字符串字典键的字符串化转换；所有外部供应商 HTTP JSON 响应统一经标准库 `json.loads` 解码。
- **存量内容寻址兼容性核查**：切换前对本机存量 `workstation` 库中所有携带内容哈希或规范化 JSON 校验的持久表（账本事件、策略规范、信号包、回测检查点、研究判断、次日计划、复盘记录、因子评估记录）执行只读往返校验；若存在极小浮点数科学计数法表示差异（如 `1e-7` vs `1e-07`），在读取校验边界提供无损规范化兼容或一次性无副作用迁移核对，确保存量记录 100% 可读且账本事件哈希零变动。
- **静态防回潮门禁**：在 Ruff `TID251` 禁用 API 列表与包卫生 AST 检查中封禁 `orjson`，同步更新根级 Agent 指南中的序列化条款。

### 2. 防过拟合试验计数同事务幂等、分层统计口径与研究 SDK 真只读隔离（`H2`）

- **`workstation` 数据库 `v7 → v8` 顺序增量迁移（零存量表重建）**：
  - 新增严格无行号表 `strategy_trial_dedup`（`STRICT, WITHOUT ROWID`），与 `strategy_trial_counter` 同驻 `workstation` 库并自动纳入每日 `core` 在线热备与恢复快照，彻底退役脱管的本地去重 JSON 文件与进程级文件锁；
  - 决策表结构形状如下：
    ```sql
    CREATE TABLE IF NOT EXISTS strategy_trial_dedup (
        dedup_key TEXT PRIMARY KEY,
        strategy_family TEXT NOT NULL,
        trial_scope TEXT NOT NULL
            CHECK (trial_scope IN ('candidate', 'walk_forward_design')),
        recorded_trials INTEGER NOT NULL CHECK (recorded_trials >= 0),
        spec_fingerprint TEXT NOT NULL,
        first_recorded_at TEXT NOT NULL
    ) STRICT, WITHOUT ROWID;

    CREATE INDEX IF NOT EXISTS idx_strategy_trial_dedup_family_scope
        ON strategy_trial_dedup (strategy_family, trial_scope);
    ```
  - 同步更新 `:memory:` 全新初始化 DDL 与顺序迁移序列，确保新建库与 `v7 → v8` 升级库字节结构 100% 同构。
- **统计试验单位与分层口径定义**：
  1. **同事务一次性提交**：试验身份查重、去重键写入与 `strategy_trial_counter` 累加必须在同一个 `BEGIN IMMEDIATE` SQLite 写事务内完成；页面重试、进程重启、并发工作进程重复提交或备份恢复后重跑同一去重键，均幂等返回既有统计且 `trial_incremented = False`。
  2. **候选搜索域（`trial_scope = 'candidate'`）**：覆盖极速初筛（Fast Screen）、二维参数高原搜索（Parameter Sweep）与写实回测（Track 2）。身份指纹完整纳入策略家族、规范化表达式/规格摘要、资产类别与标的池约束、可交易掩码、预处理配置、业务起止日期与执行费率假设，**不包含 `lake_generation_id` 或上游补洞批次**（客观数据修补或重述后的同假设复核不计为新的人为调参试验）。二维参数搜索按每个具体参数格点生成候选去重键：同一网格重跑增量恒为 `0`，部分重叠的新网格仅对未登记过的新增格点计入增量与样本 Sharpe。
  3. **滚动验证元策略域（`trial_scope = 'walk_forward_design'`）**：去重键完整覆盖上述基础假设以及 `train_days`、`test_days`、`step_days`、`purge_days`、`embargo_days`、`expanding` 与候选参数集合。折内短窗口样本内训练选参作为元策略内部因果定参步骤，**严禁将短窗样本内 Sharpe 混入全区间 `strategy_trial_counter.sharpe_samples_json` 方差池，也严禁按 `折数 × 参数数` 膨胀试验次数**；每套不重复的滚动验证设计按 `1` 次元策略设计试验记录并评估样本外拼接净值，彻底消除“样本外验证期越长、折数越多则 DSR 越低”的统计畸变。
  4. **存量脏计数审计归零能力**：提供显式运维/管理动作，先将封板前开发期残留的 `strategy_trial_counter` 快照导出留档，再在同一事务内清空计数器与去重表，供 `v0.1.0` 正式启用干净基线。
  5. **重计算取消检查点与有界等待**：在二维参数格点循环与滚动验证窗口循环之间增设轻量取消检查点，并对交互式重计算请求实施同指纹单飞（Singleflight）合并与有界排队上限，避免重复连点堆积无效后台工作；已完成候选搜索的结果即使前端关闭页面也按实际已执行语义一致落账。
- **研究 SDK 真只读默认契约**：
  - `open_research_client` / `ResearchClient` 默认 `read_only: bool = True`：所有底层 SQLite 库统一以只读 URI（`mode=ro`）打开，路径缺失时直接明确报错，绝不在空目录静默创建数据库文件、绝不执行迁移、绝不改写正式试验计数表，并对写方法（注册自定义因子/外部信号）在只读实例上显式拒绝；
  - 仅当调用方显式声明 `read_only=False` 时才开放可写持久化能力，保障未来 `DuckDB` SQL 对账与仓外 `uv run --with marimo` 交互探索对实盘状态 100% 零污染。

### 3. 前端开市日历时钟、跨日代际缓存一致性、`FULL` 耐久与 Mac mini 可验证切版（`H3`）

- **前端 `QueryClock` 绑定真实交易所开市日历**：
  - 由后端系统/市场元数据契约提供 `reference` 库权威开市日期有序序列（随系统启动与日历刷新缓存）；
  - 前端 `QueryClock` 状态库用开市日历二分邻接查找替代纯星期推算（`shiftWeekday`）：前进、后退、键盘快捷键与 `⌘K` 时间跳转一律落位真实开市交易日并保留所选业务阶段（`PRE_OPEN` / `POST_CLOSE`），不越过 `liveDate` + `livePhase` 实时上界；当处于日历首尾边界或开市日历尚未就绪时禁用步进按钮并展示明确中文原因（自然日浏览仅保留在事件月历等显式自然日视图）。
- **跨日与数据湖代际推进的精确缓存失效闭环**：
  - 实时模式（`mode === "live"`）下的业务查询键统一锚定当前有效 `(liveDate, livePhase)`；进入历史模式（`mode === "historical"`）后严格锁定用户选定的 `(asOfDate, phase)`，跨日、休眠唤醒与重连均不篡改历史观测点；
  - 当系统健康轮询观测到 `current_clock` 跨日推进或数据集 `lake_generation_id` 递增时，按业务域与数据集依赖映射主动使受影响的活跃查询失效重拉（仅低优无关表代际变化时不触发无关工作台重拉）；重拉失败时保留旧快照及其原始业务日期徽标并提示更新失败，严禁在顶栏显示新日期而主画布静默展示旧代际数据。
- **按库分级的 SQLite 写入持久性与短命线程连接释放**：
  - `SQLitePool` 增加可配置的写同步级别策略（默认 `NORMAL`，核心账本与主档库显式配置为 `FULL`）；在每次新建可写连接时执行 `PRAGMA synchronous = FULL` 并可通过 `PRAGMA synchronous` 回读核验，确保手工记账、交割单批量导入、后台自动跟跑与 CLI 写入口无一遗漏，而高频摄取状态库 `lake_catalog` 保持 `NORMAL`；
  - 明确短命工作线程退出时的线程本地连接关闭契约（或弱引用终结器安全回收），确保长稳常驻进程连接句柄数收敛于活跃工作线程上限。
- **常开 Mac mini 可验证发布切版与安全回退工具**：
  - 将 `deploy/macos/` 手工步骤收敛为自动化切版与预检命令（如 `task deploy-macos` / `ditto ops deploy-macos`）：固化候选版本目录（程序、静态 Web、默认配置、环境锁哈希与契约 SHA-256），与用户独立持久化状态根分离；
  - **切版前置硬核查**：校验三清单版本与契约身份一致、核查目标代码注册的数据集（如 39 表含 `C1` 核心表）在本地 `lake_catalog` 水位齐备且 `ditto data doctor` 通过、生成切换前 `core` 热备回执、校验三颗 SQLite 库当前 `PRAGMA user_version` 不高于目标版本支持上限；
  - **切版后在线核验与防盲退保护**：踢起 `launchd` 服务后自动核验进程存活、监听端口、`git_sha`、单调度器心跳与 `/readyz` 就绪态，输出切换回执；执行回退前强制比对上一版支持的 `user_version` 与当前磁盘数据库 `user_version`，若新版本已完成库结构升级或写入不兼容账务，则硬阻断盲目二进制降级并提示使用切换前备份快照走标准恢复流程。

---

## Testing Decisions

- **好测试的标准**：只针对外部可观测行为、持久化不变量、故障恢复前后一致性与真实跨边界契约做断言（例如“相同输入跨备份恢复后 DSR 概率与试验计数不变”、“4,120 对真实开市日前后跳转零误差”、“新开工作线程写连接回读同步级别确为 `FULL`”），不绑死内部私有函数名或中间缓存结构。
- **收敛至 4 处既有最高层测试接缝（零新建平行测试框架）**：
  1. **研究统计幂等、只读 SDK 与单轨 JSON 契约接缝（应用层双速回测/研究集成测试 & 策略存储测试）**：
     - 覆盖 `fast-screen`、`parameter-sweep`（全重叠与部分重叠网格）、`walk-forward`（同设计重试、跨两个已启动服务实例、写入中途异常、`core`/`full` 备份恢复到新目录重跑、仅修改 `step_days`/`purge_days`、以及模拟上游数据补洞代际递增后同假设重跑）与 `Track 2` 的试验计数和 DSR 一致性；
     - 验证 `open_research_client` 默认只读模式在空目录不建库、对正式库写操作明确拒绝，以及 `workstation v7 → v8` 迁移与 `:memory:` DDL 100% 同构；
     - 验证清退 `orjson` 后全路由契约序列化、宽事件 JSONL 日志、外部数据源解码及存量内容寻址记录摘要 100% 兼容，且包卫生门禁拒绝 `import orjson`。
  2. **前端开市日历时钟与跨日代际失效接缝（前端 `query-clock` 状态与工作台壳层响应性测试）**：
     - 用完整多年度真实交易所开市日历（含国庆、春节跨周长假及首尾边界）双向验证 `stepTradingDay(-1 | 1)` 100% 精确无休市日误落；
     - 用 MSW 模拟常驻页面跨业务日（如 `D-1 → D`）及数据集 `lake_generation_id` 推进：验证相关活跃视图自动重拉对齐新代际、无关表代际推进零多余请求、历史模式锁定不漂移、以及重拉报错时保留旧值原日期提示。
  3. **数据库写入耐久、连接收敛与 Mac 切版/恢复接缝（平台存储池集成测试 & 运维 CLI 集成测试）**：
     - 多线程并发打开 `workstation` / `reference` / `lake_catalog` 连接回读校验 `PRAGMA synchronous` 分级生效，验证批量短命线程执行完毕后活跃连接句柄不随历史线程数线性滞留；
     - 在隔离临时目录演练候选版本发布预检、缺 `C1` 表水位阻断、`v8` 数据库向 `v7` 旧版回退阻断保护，以及断开原目录后从 `core` 备份完整恢复手工账本现金/批次、主档身份与试验去重状态。
  4. **全栈系统 E2E 终验接缝（根级 Playwright `tests/system/`）**：
     - 在无 `orjson` 的生产构建单进程同源托管态下，验证 17 条权威路由核心旅程与可访问性门禁全绿。
- **先例参考**：复用仓库既有双速回测 API 集成测试、策略存储与 `workstation` 布线同构单测、备份恢复集成测试、包卫生静态门禁单测、前端 `query-clock-reactivity` 壳层测试以及根级系统旅程测试。

---

## Out of Scope

- **暂不建设外置盘/云端备份同步链**：按维护者裁决，当前常开 Mac mini 先保持本地 `core` 热备，待后续物理外置加密盘到位后再开启跨介质挂载复制，本票不引入 `restic`、`age` 或云对象存储依赖。
- **不引入新的序列化或计算第三方库**：不引入 `msgspec`、`ujson`、`Numba`、Rust `PyO3` 扩展或 `LightGBM` 等生产 ML 依赖；`DuckDB` 维持在 `research` 依赖组按需做只读 SQL 复核，`marimo` 维持 `v0.1.0` 后通过 `uv run --with marimo` 零锁文件侵入方式按需试用。
- **不做无实测瓶颈的前端架构扩张**：不引入全站 SSE 事件流、Apache Arrow IPC 二进制传输、Web Worker 计算池、自研 Canvas 热图或 React Compiler；仅在后续实测存在可重复打开提速时再单独评估解除 `vendor-ui` 强制合包。
- **不放宽质量门禁标准**：维持全仓及 PR 补丁 `>= 90%` 覆盖率红线与服务端 `ditto-main` 双门禁不变。

---

## Further Notes

### 与本机实盘追平及 `Stage S5`（`local-216`）的整体执行编排

在启动代码开发前，先在常开 Mac mini 本机完成一次**零代码变更的实盘追平（Pre-S5 Live Catch-up）**：使用当前 `main` CLI 补齐新增的 `#38 cb_bar_daily` 与 `#39 rate_exchange_repo_daily` 水位 → 运行 `ditto data doctor` 确认 39/39 表全绿 → 生成 `core` 热备 → 将常驻 `:8100` `launchd` 服务从旧版 `4000bac23` 切换至最新 `main`，让 Phase G6–G8 与 Stage S4 先行进入日常实盘运行。随后按单一串行队列依次推进 `local-216`（`S5A → S5B → S5C`）与本票（`H1 → H2 → H3`）：

| 批次 | 核心交付范围 | 有序实施步骤 | 验证命令与量化退场门（Exit Criteria） |
| --- | --- | --- | --- |
| **`H1`**<br>清退 `orjson` 与单轨 JSON 收口（OSV 零豁免） | - 生产依赖清单与三平台环境锁、`osv-scanner.toml`<br>- 平台基础层统一标准库 `json` 规范原语与宽事件日志序列化<br>- 后端 ASGI `pydantic_core.to_json` 默认响应类<br>- 全仓原 `orjson` 编解码调用点、Ruff `TID251` 与包卫生门禁、`AGENTS.md` | 1. 在平台层封装紧凑 UTF-8 标准库 `json` 原语（覆盖排序摘要、2 空格缩进、`dataclass`/UTC 时间/非字符串键），只读扫描核对本机存量 `workstation` 内容寻址记录零摘要漂移<br>2. 将 ASGI 默认响应渲染器切至 `pydantic_core.to_json`，外部 HTTP 数据源解码与内部持久化/日志全部切至标准库 `json`<br>3. 从依赖清单卸载 `orjson`、刷新锁文件并清空 `osv-scanner.toml` 全部 3 条豁免<br>4. 在 Ruff `TID251` 与包卫生门禁封禁 `orjson`，同步更新 `AGENTS.md` | - `task arch-check`<br>- `task check-contract`<br>- `task verify-push -- --full`<br>- **退场门**：<br>  1. 直接生产依赖降至 **25 项**，`uv.lock` 零 `orjson`，`osv-scanner.toml` 为 **0 条豁免**且安全快速门全绿<br>  2. 全仓生产与测试源码零 `import orjson`，静态卫生门禁拦截回潮生效<br>  3. 账本、契约、策略与研究存量记录往返读写及哈希校验 100% 通过 |
| **`H2`**<br>DSR 试验计数同事务幂等、分层口径与研究 SDK 真只读 | - `workstation` SQLite `v7 → v8` 迁移与 `:memory:` 同构 DDL（`strategy_trial_dedup`）<br>- 双速回测与 Track 2 试验去重、网格逐点去重、Walk-Forward 元策略独立计次、取消检查点与有界单飞排队、显式审计归零动作<br>- `ResearchClient` 默认 `read_only=True` 真只读隔离 | 1. 落地 `workstation v8` `strategy_trial_dedup`（`STRICT, WITHOUT ROWID`），将查重与 `strategy_trial_counter` 递增收口至同一 `BEGIN IMMEDIATE` 事务并删除 `trial_dedup_keys.json` 读写逻辑<br>2. 补齐二维参数搜索逐格点去重键与滚动验证完整设计指纹（含步长与隔离参数），剥离数据湖代际使数据修补重算不增试验数，将 Walk-Forward 改为元策略级独立计次（不乘折数 $F$、不混短窗样本内方差池），并提供留快照审计归零入口<br>3. 为交互式重计算补齐循环间取消检查点与有界等待上限<br>4. 将 `open_research_client` 默认改为 `mode=ro` 真只读（空根不建库、写接口显式拒绝） | - `task pit`<br>- `task verify-push`<br>- **退场门**：<br>  1. 合成滚动验证夹具在同实例重跑、双进程错峰提交、`core`/`full` 空目录恢复后试验数与 DSR 100% 恒定；仅改 `step_days` 被准确识别为新设计；同一 `5×5` 网格连跑两次增量为 `+25 → +0`<br>  2. `workstation v7 → v8` 迁移与 `:memory:` DDL 同构门禁 100% 通过<br>  3. `open_research_client` 默认指向空目录抛明确缺失错误且磁盘 0 新建 SQLite 文件 |
| **`H3`**<br>前端开市日历/跨日缓存、`FULL` 耐久、Mac 切版工具与 `v0.1.0` 封板 | - 后端开市日历查询契约与前端 `QueryClock` 日历邻接步进、跨日/代际精确缓存失效<br>- `SQLitePool` 按库 `PRAGMA synchronous = FULL` 策略与短命线程连接确定性释放<br>- `deploy/macos` 可验证切版/防盲退工具与本地补丁未覆盖行提示<br>- 全栈 39 表 + 17 路由 `v0.1.0` 终验与台账清空 | 1. 打通 `reference` 开市日历至前端 `QueryClock` 替换纯星期推算，并在壳层接入跨业务日与数据集代际变化的选择性查询失效（失败保旧值与原日期）<br>2. 为 `workstation` 与 `reference` 连接池启用逐连接 `synchronous = FULL` 及回读核验（`lake_catalog` 保 `NORMAL`），收敛短命工作线程退出连接释放<br>3. 落地 Mac mini 自动化发布预检、切换回执与高 `user_version` 防盲退工具，并在本地验证输出中前置提示补丁未覆盖分支<br>4. 在常开 Mac mini 完成候选切版、审计归零开发期试验计数、39/39 `ditto data doctor`、全 17 路由双主题终验，清空活跃任务台账准备签发 `v0.1.0` Tag | - `task pit`<br>- `task check-contract`<br>- `task verify-push -- --full`<br>- `ditto data doctor`<br>- **退场门**：<br>  1. 2010–2026 全量相邻开市日双向步进 **0 错位**；模拟跨日与代际递增后常驻视图自动对齐新代际，无关表更新 0 多余请求<br>  2. 多线程新建 `workstation`/`reference` 写连接回读 `synchronous == 2 (FULL)`，24 次短命线程退出后无滞留空闲连接<br>  3. Mac mini 切版工具通过高版本库回退阻断演练，本机常驻 `:8100` 39 表 + 17 路由 + 全量双门 100% 绿灯，达成 **`v0.1.0` 正式签发与基建封板条件** |

### 工程停止条件（Stop Rule）

当 `local-216` 与 `local-225` 全部合入并在常开 Mac mini 上完成 `v0.1.0` 切版签收（次日计划可从历史输入对照当日修订数据、信号可追踪至手工账本并满足 7 项资金守恒、同一量化实验跨重启与恢复统计恒定、本机具备可验证切版与恢复回执）后，**立即结束基础架构与工具链改造周期**。后续仅保留例行安全补丁与独立的 Python 3.14 维护升级，全部主力研发预算转向策略研究、DuckDB/`marimo` 样本外交叉复核与每周实盘执行 Alpha 复盘。
