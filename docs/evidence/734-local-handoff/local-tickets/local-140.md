# local-140 · 开发期参照依赖的可行性与金样生成方案

- 本地 ID　local-140
- 状态　研究完成，已关闭
- 标签　`wayfinder:research`（AFK）
- 负责人　代理（研究子代理），已完成
- 父票　[因子、研究与回测能力复评与顶尖个人量化平台改进决策地图](local-136.md)
- 关联　[改进实施规格](local-138.md)的批次 B1 · [第一轮裁决](local-137.md)第 4 项
- Blocked by　无
- 创建／更新　2026-12-06／2026-12-07
- GitHub 同步　未同步，URL 无

## Question

改进规格批次 B1 要引入一个仅开发期的参照依赖，为 RSI、MACD、ATR、波动率与全部算子生成参照金样。开工前需要确认三件事：

1. 候选参照库在本机能否安装：Apple M1、仓库的 Python 版本、uv 的开发依赖组。候选包括 TA-Lib 的 Python 包，以及其他能给出独立数值的库。
2. 各候选的许可、维护状态与口径：Wilder 平滑、MACD 种子、预热与不稳定期的处理方式，与通达信等行情软件的差异。
3. 金样怎么生成与保全：怎样记录参照来源、版本、容差；怎样用变异确认测试会失败；时序算子的时间语义差异怎样对齐后才比较。

## 取证指路

- 仓库约束：根 AGENTS 的依赖条款、`pyproject.toml` 与 `uv.lock`、`.venv` 的 Python 版本。
- 现有实现：`packages/features/src/ditto_features/technical_analysis/service.py`、`factors/technical.py`、`expression/codegen/`。
- 现有测试：`packages/features/tests/unit/test_operator_golden_data.py`、`technical_analysis/test_service_unit.py`。
- 既有裁决：[第一轮裁决](local-137.md)第 4 项，仅开发期、不进生产依赖。

## 现行用法（2026-12-07）

TA-Lib 0.8.4 仅在隔离环境重生成冻结金样。常规开发与 CI 直接用含输入哈希、生成版本和容差的金样，缺文件或内容校验失败时报告错误。12 月 6 日讨论的根 dev 依赖、三平台安装 TA-Lib 和对应 SBOM 核对已撤回。实际实施与缺值、预热验收见[统一计划](local-138.md#testing-decisions)。

## 2026-12-06 可行性结论与当时建议

报告：[开发期参照依赖的可行性与金样生成方案](../../../research/2026-12-06-ditto-indicator-oracle-dependency.md)。结论均为本机实测，另注者除外。

1. **可行。** TA-Lib（PyPI 名 `TA-Lib`）0.8.4 在本机装上并算出 RSI、MACD、ATR；复刻仓库约束的 `uv lock` 通过；wheel 自带 C 库，只依赖系统库，原生接受 `polars.Series`，不带入 pandas。
2. **放法。** 根 `pyproject.toml` 的 dev 依赖组，精确钉 `TA-Lib==0.8.4`，由 integrator 更新 `uv.lock`。下载约 4 到 5 MiB，无新增传递依赖。只在 macOS arm64 验证了运行，Linux 与 Windows 只验证到可解析与有 wheel，首个 PR 须在三类 runner 跑通后再合并。
3. **口径。** TA-Lib 的 RSI 与 ATR 是 Wilder 平滑、以简单平均作种子；仓库快照用简单平均，两者永不收敛。表达式语言现在没有能表达 Wilder 平滑的算子，因子库的 `rsi_14` 只改公式修不好，需要新增递归算子或改成 Python 型实现。表达式里嵌套的时序算子每层各错开一行，`macd_hist` 与 `cci_20` 因此与标准定义对不上。
4. **金样。** 42 个算子里 21 个可由 TA-Lib 对账（按算子实际可见窗口独立对齐，例如 ts_delta 与 ts_pct_change 同行比较），其余 21 个用教科书公式、手算样例与数学性质。2026-12-06 更正：原写 23 个。其中 `max2`、`min2` 是两列逐元素取大取小（`_scalar_operators.py:41`），TA-Lib 的 MAX、MIN 是单列滚动极值，不能对账，改用 numpy 逐元素参照。容差取相对 1e-9 加绝对 1e-12。金样以 TA-Lib 为唯一写盘来源，因为参照库之间在 MACD 种子上也有分歧。
5. **降级。** 不用 `importorskip`：参照库装不上时让用例失败并给出明确信息，用例数与跳过数纳入套件证据核验。缺失值语义两边完全不同，不能靠参照库对账，另用手算样例与性质测试。

当时提出的后端 SBOM 核对以参照库加入 dev 组为前提，12 月 7 日裁决已取消该前提。

对仓库做过的非读取动作：只新建了报告文件。为取得仓库口径的数值，用仓库 `.venv` 的解释器在临时目录只读执行过一次 `ditto_features` 代码；临时环境约 1.5 GB 已整体删除。
