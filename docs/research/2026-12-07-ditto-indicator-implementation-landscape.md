# 知名开源项目手写还是用库：指标实现、验证手段与约定对照

| 项 | 内容 |
|---|---|
| 日期 | 2026-12-07 |
| 问题 | Ditto 全部手写指标与因子算子（Polars 表达式 + Python）。本笔记回答：知名开源项目实际怎么做、怎么证明正确、哪些约定值得借 |
| 方法 | 只读 `curl` 到 raw.githubusercontent.com、`git ls-remote` 取提交号、WebFetch 与 WebSearch 读官方文档；未克隆、未运行任何项目代码 |
| 约束遵守 | 只新建本文件；未跑测试套件；未运行 gh；`api.github.com` 调用 4 次（只取目录树）；Ditto 侧只读查看 `_ts_operators.py`、`_visitor.py` |
| 标注 | 「读到」指读了该提交的源码或测试；「文档」指官方文档页；「README 级」指只读了项目 README；「推断」指本笔记基于读到的事实做的推理 |

## 结论

1. **所查的内置指标有自有实现。** Qlib、zipline-reloaded、Lean、NautilusTrader、vectorbt 与 Backtrader 都有自行实现的指标或算子。Backtrader 与 vectorbt 同时提供可选 TA-Lib 调用，freqtrade 的 stable 分支将 `TA-Lib<0.9`、`technical` 与 `ft-pandas-ta` 列入依赖。[Backtrader 策略接口](https://www.backtrader.com/docu/talib/talib/) · [vectorbt 指标工厂](https://vectorbt.dev/api/indicators/factory/)
2. **验证靠外部参照，TA-Lib 是最常见的参照**。zipline 把用 TA-Lib 算出的数值冻结成字面量；Lean 用外部数据文件的列，但文件没写数值来源；vectorbt 与 zipline 在测试里按需导入 TA-Lib。其次是手算小序列（Nautilus、technical）和测试内用 pandas 重算（Qlib、zipline、Lean 的 EMA）。「手写 + 外部对账」是行业常态；但每家都有自指式用例，Ditto 的问题是测试只有这一档。
3. **Ditto 手写优势里真实的**：(a) 窗口口径自定——上述引擎都把当期行算进窗口，把时点安全放到别处（Qlib 放在标签 T+1→T+2）；(b) 零原生依赖——6 个引擎都没有指标库依赖；(c) 缺失值语义自己定——Qlib 明说空值处理是用户责任。
4. **属于错觉的**：(a)「手写自然符合教科书定义」——Ditto 的 RSI、ATR 用简单平均，`ts_ema` 用 `adjust=True`，而 Lean、Nautilus、backtrader、talipp、TA-Lib 一致是「简单平均作种子 + 递推」；(b)「手写避免预热陷阱」——Qlib 滚动算子 `min_periods=1`、vectorbt 默认 RSI 用简单平均且 ATR 用 EMA、zipline 的 RSI 是简单平均、ta-rs 的 RSI 复用首值起算的 EMA，各家互相不一致，只有外部参照能裁决；(c)「嵌套对齐手写就没事」——错位来自每个算子内部的 `shift(1)`，Qlib 与 zipline 都是在表达式树上算回看长度。
5. **可借的做法**：(1) 冻结金样（zipline）；(2) 按定义变体分列对账并写明显式容差（Lean）；(3) 平滑类型具名、默认值与预热期显式化（Lean、Nautilus）；(4) 在表达式树上传播回看长度，历史不足即失败（Qlib、zipline）；(5) 等价写法差分测试（Qlib）；(6) TA-Lib 只作开发期参照并放在导入守卫之后（zipline、vectorbt）。
6. **推荐会改变的触发条件**：Ditto 接受「窗口含当期」并把时点安全挪到决策或执行层；或指标扩展到 TA-Lib 的不稳定函数族（HT、MAMA、T3 等），手写成本明显上升；或 polars-talib 修掉空值传染、Decimal 崩溃、预热给 NaN 这三项（2026-12-07 探针结论）。

## 1. 各项目怎么实现

基线（任务说明与 2026-12-06、12-07 笔记，未重新推导）：Ditto 42 个算子编译为 Polars 表达式，窗口左闭（不含当期），RSI 与 ATR 用简单平均，嵌套时序算子每层错一行。

| 项目（提交） | 语言 | 手写还是包库 | 生产源文件（读到） | 怎么测（读到） |
|---|---|---|---|---|
| Qlib（microsoft/qlib `main@54355232`） | Python + pandas | 手写 | `qlib/data/ops.py`：`Rolling` 用 `series.rolling(N, min_periods=1)`（L742–755），`Ref` 用 `shift(N)`（L800–809），`EMA` 用 `ewm(span=N, min_periods=1)`，未传 adjust（L1368–1383），`PairRolling` 用滚动 corr、cov（L1415–1433） | `tests/ops/test_elem_operator.py`：用 pandas `shift` 重算 `Abs($close-Ref($close,1))`；`tests/ops/test_expression_compatibility.py`：两种写法 `assert_frame_equal(check_exact=True)` |
| zipline-reloaded（`main@bdf356f`） | Python + numpy + numexpr | 手写；TA-Lib 只是可选的测试参照 | `src/zipline/pipeline/factors/basic.py`：SMA 为 `nanmean`（L118–119），指数加权是固定窗口的加权平均（L188–207、L396–400）；`factors/technical.py`：RSI `window_length = 15`，涨跌幅简单平均（L42–64），MACD 信号用窗口指数权重（L373–385）；`pyproject.toml` L65–66 把 ta-lib 注释掉 | `tests/pipeline/test_technical.py`：冻结的 TA-Lib 数值，运行时可选导入；`tests/pipeline/test_engine.py::test_ewm_stats` 对 pandas 结果 |
| Lean（QuantConnect/Lean `master@5871a1d`） | C# | 手写 | `Indicators/RelativeStrengthIndex.cs`、`AverageTrueRange.cs`、`WilderMovingAverage.cs`、`ExponentialMovingAverage.cs`、`MovingAverageConvergenceDivergence.cs`、`Common/Indicators/RollingWindow.cs` | `Tests/Indicators/*Tests.cs` 对 `Tests/TestData/spy_with_indicators.txt`、`spy_atr_wilder.txt`、`spy_atr.txt`、`spy_with_macd.txt`、`spy_ema.csv` |
| NautilusTrader（`nightly@56b38c2`） | Rust | 手写 | `crates/indicators/src/momentum/rsi.rs`、`volatility/atr.rs`、`average/{mod,rma,ema}.rs`（`MovingAverageType` 工厂）；该提交下 `nautilus_trader/indicators/` 已不存在（HTTP 404） | 各文件内嵌 `#[cfg(test)]`，手算小序列 |
| vectorbt（polakowo/vectorbt `master@16eae93`） | Python + Numba | 手写；TA-Lib 可选包装 | `vectorbt/indicators/factory.py`（`IndicatorFactory`；L3431–3511 `get_talib_indicators`、`from_talib`）、`basic.py`（RSI、ATR、BBANDS 等由工厂生成）、`indicators/nb.py`（Numba 核）、`generic/nb.py`（`ewm_mean_1d_nb`，L938–943） | `tests/test_indicators.py`：`talib_available` 守卫（L36–40），`test_from_talib`（L1996 起） |
| backtrader（`master@b853d7c`） | 纯 Python | 手写 | `backtrader/indicators/basicops.py`（`ExponentialSmoothing`，L367–412）、`smma.py`、`ema.py`、`rsi.py`、`atr.py` | `tests/test_ind_*.py`：冻结的 6 位小数字符串；`tests/testcommon.py` L210–223 逐点比较 |
| freqtrade（`stable@5defb92`）+ freqtrade/technical（`main@07def0d`） | Python（pandas、numpy） | **不手写，依赖库** | 主仓 `pyproject.toml` L50–52：`TA-Lib<0.9`、`ft-pandas-ta`、`technical`；主仓 `freqtrade/technical/` 已不存在。`technical/qtpylib.py` L4 转出 `technical/vendor/qtpylib/indicators.py`：`heikinashi` 内 `import talib`（L115–118），`hull_moving_average` 标注弃用并让用户直接用 `talib.HMA`（L324–329）；`technical/pyproject.toml` L27 `TA-lib>=0.8.0`；模板 `freqtrade/templates/sample_strategy.py` L35 `import talib.abstract as ta` | `technical/tests/test_indicators.py`：手算期望列表（`test_rma`，L108–122） |
| vectorbt PRO | 未读 | 包装 TA-Lib | 官方功能页：`vbt.talib("RSI")` 把 TA-Lib 函数包进与自有指标相同的类，`vbt.talib_func` 直接调用并附带广播、缺失值处理、时间周期 | 文档级 |

指标库简表：

| 库（提交） | 语言 | 定义要点（读到） | 测试 |
|---|---|---|---|
| talipp（`main@f65d54`） | 纯 Python | `talipp/indicators/EMA.py`：前 period 个值取简单平均作种子，再按 `2/(period+1)` 递推；`RSI.py`：需要 period+1 个值，种子是前 period−1 个涨跌幅中涨、跌部分的和除以 period−1，随后立即做 Wilder 递推 | 未找到测试目录 |
| ta（bukosabino，`a8904107`） | Python + pandas | `ta/utils.py` L64–66：`_ema` 为 `ewm(span, min_periods, adjust=False)`，`_sma` 为 `rolling` | RSI 文件与测试未读到 |
| TTR（`master@76e5618`） | R + C | `R/RSI.R` L93–98、`R/ATR.R` L95–101：默认 `EMA(wilder=TRUE)`；`R/ATR.R` L23 称 ATR 是 TR 的 Wilder 式平均 | 未读到 |
| ta crate（greyblake/ta-rs `master@ecd65d8`） | Rust | `src/indicators/exponential_moving_average.rs`：`k = 2/(period+1)`，首个输入直接作当前值（L70–95）；`relative_strength_index.rs` L4 复用该 EMA 平滑涨跌幅，不是 Wilder | 文件内嵌测试，`rsi.next(10.0) == 50.0` 等（L164–197） |
| mintalib（furechan/mintalib `main@dc86424`） | Cython | README L3：Cython 实现，基于 numpy，提供 numpy、pandas、polars 三种接口；L68–72：polars 表达式工厂，参数在前；PyPI 0.1.13 只依赖 numpy | `tests/test_functions.py` 把包装结果与 `core.calc_*` 比较（L73、L116–127），属内部自洽 |
| pandas-ta | 未读到 | 原仓库 `twopirllc/pandas-ta` 与 `pd-ta/pandas-ta` 均返回 Repository not found；分叉 `xgboosted/pandas-ta-classic`（`3eb1834c`）可达，但猜测的路径均 404 | 未读到 |

## 2. 怎么证明正确

| 手段 | 谁在用（文件） | 细节 | 对 Ditto 的含义 |
|---|---|---|---|
| 冻结的外部金样 | zipline `tests/pipeline/test_technical.py::TestRSI`（L553–585） | 注释写明数值由 `from talib import RSI` 生成后写死，3 组种子各 3 列；BBANDS、STOCHF 在运行时直接调 `talib`，缺 TA-Lib 或 numpy 2 时跳过（L25–31、L85、L205） | 仓库运行时不需要 TA-Lib，金样是一次性生成的字面量 |
| 外部数据文件 | Lean `Tests/Indicators/*Tests.cs` 与 `TestHelper.TestIndicator` | 列名 `RSI 14`、`RSI 14 Wilder`、`Average True Range 14`；MACD 容差 1e-4；文件头与测试都没写数值来源 | 用列名显式区分定义变体 |
| 手算小序列 | Nautilus `rsi.rs` 内嵌测试；`technical/tests/test_indicators.py::test_rma` | `[1,2,1,3] → 75.0`；`test_rma` 写明前 5 个值的 SMA 作种子，之后 `(prev×4+current)/5`，并注明预热 period−1 根、与 TA-Lib 的 lookback 一致 | 同时覆盖种子与递推 |
| 测试内独立重算 | Qlib `test_elem_operator.py`；zipline `test_engine.py::test_ewm_stats` 与 MACD 信号用例；Lean `ExponentialMovingAverageTests.EmaComputesCorrectly` | 用 pandas 或同一公式在测试里再写一遍 | 与 Ditto 现状同类，属自指：能抓实现漂移，抓不到定义错误 |
| 等价写法差分 | Qlib `tests/ops/test_expression_compatibility.py` | 两种表达式写法结果 `check_exact=True` 相等 | 可移植为「`macd_hist` 等于 MACD 减信号」的数值恒等检查 |
| 无出处快照 | backtrader `tests/test_ind_atr.py` | `chkvals = [['35.866308', '34.264286', '54.329064']]`，无来源说明 | 最弱一档 |

推断：zipline 的 `test_rsi` 只喂 15 行，而 TA-Lib RSI(14) 的 lookback 是 14（`src/ta_func/ta_RSI.c` L74–80），首个输出由前 14 个涨跌幅累加而成（L147–165、L199–202）。所以该用例只验证了种子，没有覆盖 Wilder 递推。这与 2026-12-06 笔记的结论一致：多喂预热数据只能消除种子差异，定义不同则永不收敛。

## 3. 定义与约定

| 来源 | EMA 种子与系数 | Wilder 与 RMA | 预热或就绪 | 当期行是否在窗口内 |
|---|---|---|---|---|
| TA-Lib（`main@175556a`，`src/ta_func/`） | 默认以前 period 个值的简单平均作种子（`ta_EMA.c` L171–185），另有可选的 `TA_EMAVariation_FIRST_BAR_SEED`（L60、L172–175）；lookback 为 period−1 加不稳定期（L63–69） | RSI：前 period 个涨跌幅累加作种子，之后 `(prevGain×(period−1)+gain)/period`（`ta_RSI.c` L147–165、L232–243）；首值 `100×gain/(gain+loss)`，和小于最小正数时输出 50（L199–207）；ATR：注释「Seed the ATR with a simple average of the True Range for the first 'period' bars」（`ta_ATR.c` L169–200） | 不稳定期默认 0；自动档 PREC_4、PREC_8 按有效位数丢弃前导值（官方文档，见第 6 节） | 含 |
| Lean | SMA 种子（`ExponentialMovingAverage.cs` L110–127，类注释 L20–21） | `WilderMovingAverage`：`_k = 1m/period`，持有内置 `_sma`，`IsReady => Samples >= _period`（递推体未逐行读）；RSI、ATR 默认 `MovingAverageType.Wilders`，MACD 默认 Exponential | `WarmUpPeriod`：RSI 为 period+1，ATR 为 period，MACD 为 slow+signal−1 | 含：`RollingWindow` 注释「this[0] refers to the most recent item」 |
| NautilusTrader | `ema.rs`：`alpha = 2/(period+1)`，第 period 个输入时 `value = seed_sum/period` 并置 `initialized`，之后递推（L120、L139–160） | `rma.rs`：同样 SMA 种子，递推 `(value×(period−1)+price)/period`（L138–158）；RSI、ATR 默认 `Wilder`（`rsi.rs` L116、`atr.rs` L131–137） | `initialized`；非有限值直接忽略 | 含（流式，每来一个值更新） |
| backtrader | `ExponentialSmoothing` 注释「A regular ArithmeticMean (Average) is used as the seed value considering the first period values of data」；`alpha = 2/(1+period)`（`basicops.py` L367–412） | `SmoothedMovingAverage` 即 `ExponentialSmoothing(alpha=1/period)`（`smma.py` L26–56）；RSI、ATR 默认 `MovAv.Smoothed`（`rsi.py` L160、`atr.py` L113） | 指标有最小周期，测试断言 `chkmin` | 含：`self.data(-period)` 表示 period 根之前 |
| vectorbt | `ewm_mean_1d_nb` 自述等价于 pandas `ewm(span, min_periods=minp, adjust=adjust)`，默认 `adjust=False`、`minp=window`（`generic/nb.py` L938–943、`indicators/nb.py` L26–31） | 没有独立 RMA：RSI 默认 `ewm=False`（简单平均），ATR 默认 `ewm=True`（`basic.py` L354–368、L682–698） | 滚动算子前 window 行为 NaN | 含 |
| zipline-reloaded | 指数加权是固定 window_length 的加权平均，每根 bar 重算，不是递推 | RSI 是简单平均（Cutler 式），`window_length = 15` | 数据不存在处给 NaN（`factors/factor.py` L1632–1638） | 含：`compute` 的 `today` 是「Row label for the last row of all arrays passed as inputs」（L1620–1621） |
| Qlib | `ewm(span=N, min_periods=1)`，未传 adjust（`ops.py` L1382） | 无 | 滚动算子 `min_periods=1`，首行起就有值；注释「now it's user's responsibility to decide whether use features in null days」（L744–745） | 含：`Ref(x, 1)` 取上一行 |
| Ditto（基线） | `ts_ema`：先 `shift(1)` 再 `ewm_mean(span, min_samples=1)`（`_ts_operators.py` L154–162） | RSI、ATR 简单平均（2026-12-06 评估） | 左闭窗口下的可用性由 `_visitor.py::_window_availability` 判定（L247–265） | **不含**：各时序算子先 `shift(1)` |

没有读到任何默认排除当期行的引擎。Ditto 的左闭是有意的时点安全设计（`_ts_operators.py` 各处注释「PIT safety: shift(1) excludes current row T」）；Qlib 的特征含 T 日收盘，时点安全靠标签与执行错开（`docs/component/data.rst` L488）。

嵌套错位怎么避免：

- Qlib：每个算子实现 `get_extended_window_size()`（`ops.py` Rolling L764–778 左扩 N−1，Ref L816–824 左扩 N，PairRolling L1449–1464）与 `get_longest_back_rolling()`（L757–762、L811–814）。`LocalExpressionProvider.expression` 按左扩长度提前加载（`data.py` L855–856），算完再 `loc[start_index:end_index]` 切回。各算子的 `_load_internal` 拿到同一段加长数据，算子内部不做移位。`base.py` 也承认局限：`Ref(Ref($close, -1), 1)` 这类写法的回看长度算不准。
- zipline：引擎说明第 2 步「information about how many extra rows each term needs from its inputs」、第 6a 步「possibly removing unneeded leading rows from the input」（`engine.py` 模块说明）；取输入用 `adjusted_array.traverse(window_length=term.window_length, offset=offsets[term, input_], ...)`（`_inputs_for_term`）；历史不足抛 `NoFurtherDataError.from_lookback_window`（L473–477）；最后按 `graph_extra_rows[term]` 切掉前导行（L708）。

推断与建议：两家都是「整棵表达式树先算出需要多长的历史，一次加载并预热，最后裁剪」。Ditto 每层嵌套错一行，根源是把排除当期的 `shift(1)` 放进了算子内部，`_visitor.py` 的 `stage_window`（L76、L213–216）是其上的补救。更稳的改法是算子一律含当期，由最外层统一取 T−1 行。这属于窗口时间语义的变更，落地时须按仓库约定走 `ditto-pit-safety` 审查。

## 4. 表达式型 alpha 引擎（Qlib 为主）

- 算子：时间序列算子直接用 pandas 的 rolling、ewm、shift；`N` 为 0 时退化为 expanding，`0<N<1` 时按 `ewm(alpha=N)`（`ops.py` L747–752）。截面处理不在表达式里，而在 Processor：`ZScoreNorm`、`RobustZScoreNorm`（中位数与 MAD×1.4826），带 `fit_start_time`、`fit_end_time`，注释强调 `fit_end_time` 不得含测试期信息（`processor.py` L228–276）。
- 多标的与缓存：表达式按单个标的求值，`Expression.load` 以「表达式字符串、标的、起止索引、额外参数」为键写入全局内存缓存 `H["f"]`（`base.py` L142 起、`cache.py` L136–164），子表达式因此被复用。
- 标签与时点：Alpha158 标签 `Ref($close,-2)/Ref($close,-1)-1`，学习处理器为 `DropnaLabel` 加对标签的 `CSZScoreNorm`（`qlib/contrib/data/handler.py` L38–39、L90）。
- vectorbt：`IndicatorFactory.from_apply_func` 有 `cache_func` 参数（`factory.py` L863）；RSI 先算一次涨跌方向，再在不同 window 间复用（`nb.py` `rsi_cache_nb`，L140–161）。
- zipline 的截面算子是 `Factor` 上的方法：`rank`、`demean`、`zscore` 均带 `mask` 与 `groupby`（`factors/factor.py` L540、L669、L732）。
- 其他 Polars 实现（README 级，未读代码）：`OctopusTakopi/toraniko-alpha101`（`4fc0627d`）自述为「An independent implementation and audit of all 101 formulaic alphas」，列有公式与中性化审计测试；`nori735/qweave`（`cb65e739`）自述 Polars 原生、Rust 加速，多个表达式进入同一 DAG 以复用公共子表达式。
- 值得借：以表达式树为缓存键并复用公共子表达式；截面归一化带显式拟合区间；标签与特征的时点关系写进文档和测试。

## 5. 缺失值

| 来源 | 做法（读到） |
|---|---|
| Qlib | 文档：停牌时 open、close、high、low、volume、money、factor 置 NaN（`docs/component/data.rst` L197）；算子层不做空值检查，交给用户（`ops.py` L744–745）；处理器有 `DropnaProcessor`、`DropnaLabel`、`Fillna`（`processor.py` L94–196） |
| zipline-reloaded | 不存在或未上市处传 NaN，`compute` 应自行处理（`factors/factor.py` L1632–1638）；SMA 用 `nanmean`；测试注释「ta-lib doesn't deal well with all nans」（`test_technical.py` L56） |
| NautilusTrader | 非有限输入被忽略且不推进计数（`rsi.rs`、`rma.rs` 的 `update_raw` 首句），效果等于把停牌日压缩掉 |
| vectorbt PRO | 文档：TA-Lib 指标包支持 `skipna=True`，晚上市的标的不会让整列为空；并提醒不同库因平滑起点不同，首批值会不同，应多载历史让预热期落在分析窗口之前 |
| Ditto 对照 | 2026-12-07 探针：polars-talib 中一个空值会让该组之后全空，Decimal 输入使进程崩溃，预热给 NaN 而非 null。与上表任何一家都不一致，是采用前必须先解决的问题 |

## 6. 行业参考定义

| 来源 | 读到的内容 |
|---|---|
| TA-Lib 官方文档 | 「Functions documented as having an unstable period start with that extra unstable-period setting at 0.」；带不稳定期的函数含 ADX、ATR、EMA、RSI、RMA 等；自动档 `UNSTABLE_AUTO_PREC_4` 让返回值的前 4 位有效数字不再依赖数据起点；lookback 示例 EMA(30) 29 → 179，RSI(14) 14 → 154，MACD(12,26,9) 33 → 208；「RSI(timeperiod=14) needs 15 price observations, because the first RSI value is based on 14 consecutive price changes」；「This is inherent to the algorithms, not something specific to TA-Lib: every implementation has to seed the recursion」 |
| 通达信官方函数表（WebFetch 摘录，个别措辞为转述） | `SMA(X,N,M)`：`Y=(X*M+Y'*(N-M))/N`；`EMA(X,N)`：`Y=(X*2+Y'*(N-1))/(N+1)`，「相当于 SMA(X,N+1,2)」；`MEMA(X,N)`：`Y=(X+Y'*(N-1))/N`，「相当于 SMA(X,N,1)」；`HHV`、`LLV`「N=0 则从第一个有效值开始」；`XMA` 标注为未来函数；表内没有独立的 RSI、ATR 函数，ATR 以 `MA(TR,10)` 示例出现；只有 TMA、AMA 标了初值，没有停牌处理说明 |
| TradingView Pine | 官方参考页与文档页抓取失败，未读到原文 |
| 同花顺 | 未找到第一方公开公式文档 |

含义：通达信的 `SMA(X,N,1)` 与 `MEMA` 都是 Wilder 型递推，但初值未写。与终端数值对账时，种子差异无法靠官方文档消除，只能多喂历史，或接受前段不可比。

## 没查到的事项

| 事项 | 情况 |
|---|---|
| Lean 外部数据的来源 | `spy_with_indicators.txt` 等文件的表头与测试均未说明数值由哪个平台或库生成 |
| Lean `WilderMovingAverage` 的递推体 | 只读到字段与就绪条件，未逐行读 `ComputeNextValue` |
| Nautilus 的 Python 包装与测试位置 | `nightly@56b38c2` 下 `nautilus_trader/indicators/`、`nautilus_trader/core/nautilus_pyo3/__init__.py` 均为 404 |
| Qlib 滚动算子的数值测试 | `tests/ops/` 只有 3 个文件，未见 Mean、Std、EMA、Corr 的数值用例；旧版 `test_ops.py` 在 v0.9.7 的猜测路径下也不存在 |
| Qlib EMA 是否 `adjust=True` | 源码未传 adjust，pandas 默认值本轮未读 pandas 文档确认 |
| zipline 流水线取数时点 | 读到的代码是窗口末行即 `today`，`_pipeline_output` 返回 `data.loc[today]`；`BEFORE_TRADING_START_BAR` 时是否已含当日收盘未核实 |
| pandas `ewm(adjust=False)` 的种子语义 | vectorbt 自述等价于 pandas；本轮未读 pandas 文档或源码 |
| TTR 的 EMA 种子 | `R/EMA.R`、`R/movingAverages.R`、`R/wilderSum.R` 均 404，只读到 `RSI.R`、`ATR.R` 的默认参数 |
| ta（bukosabino）的 RSI 与测试 | 猜测路径均 404，只读到 `ta/utils.py` |
| pandas-ta 的实现与测试 | 原仓库不可达，分叉路径未猜中 |
| talipp 的测试 | `test/test_indicators.py`、`tests/unittests.py` 均 404 |
| backtrader 快照值的来源 | `chkvals` 无注释说明 |
| TradingView Pine `ta.rsi`、`ta.atr`、`ta.ema`、`ta.rma` 原文 | 页面抓取失败。搜索引擎摘要称 `ta.rma` 以 `ta.sma(source, length)` 起算、alpha 为 1/length，未经直接核实 |
| 同花顺公式函数第一方文档 | 未找到公开页面；检索到的第三方 RSI 写法不作证据 |
| TA-Lib 的空值行为 | 本轮未读文档与源码 |
| vectorbt PRO 的自建指标 | 只读了功能页，未读代码 |
| Alpha101 的 Polars 实现 | 只读两个项目的 README，未读代码与测试 |
| Ditto 手写与库的性能对比 | 本笔记未做任何性能测量 |

## 来源

仓库源码与测试（均于 2026-12-07 读取，提交号由 `git ls-remote` 取得）：

- microsoft/qlib `main@543552324638`：`qlib/data/ops.py`、`qlib/data/base.py`、`qlib/data/data.py`、`qlib/data/cache.py`、`qlib/data/dataset/handler.py`、`qlib/data/dataset/loader.py`、`qlib/data/dataset/processor.py`、`qlib/contrib/data/handler.py`、`docs/component/data.rst`、`tests/ops/test_elem_operator.py`、`tests/ops/test_expression_compatibility.py`、`tests/ops/test_special_ops.py`
- stefan-jansen/zipline-reloaded `main@bdf356fa8af4`：`src/zipline/pipeline/factors/__init__.py`、`basic.py`、`technical.py`、`factor.py`，`src/zipline/pipeline/engine.py`，`src/zipline/lib/adjusted_array.py`，`src/zipline/algorithm.py`，`src/zipline/gens/tradesimulation.py`，`pyproject.toml`，`.github/workflows/conda_talib.yml`，`tests/pipeline/test_technical.py`、`test_engine.py`、`test_statistical.py`
- QuantConnect/Lean `master@5871a1d2832b`：`Indicators/RelativeStrengthIndex.cs`、`AverageTrueRange.cs`、`WilderMovingAverage.cs`、`ExponentialMovingAverage.cs`、`MovingAverageConvergenceDivergence.cs`、`WindowIndicator.cs`、`SimpleMovingAverage.cs`、`MovingAverageType.cs`、`MovingAverageTypeExtensions.cs`，`Common/Indicators/RollingWindow.cs`，`Tests/Indicators/RelativeStrengthIndexTests.cs`、`AverageTrueRangeTests.cs`、`MovingAverageConvergenceDivergenceTests.cs`、`ExponentialMovingAverageTests.cs`、`TestHelper.cs`，`Tests/TestData/spy_with_indicators.txt`、`spy_atr_wilder.txt`
- nautechsystems/nautilus_trader `nightly@56b38c2b315e`：`crates/indicators/src/lib.rs`、`crates/indicators/src/average/mod.rs`、`rma.rs`、`ema.rs`、`crates/indicators/src/momentum/rsi.rs`、`crates/indicators/src/volatility/atr.rs`
- polakowo/vectorbt `master@16eae937db92`：`vectorbt/indicators/factory.py`、`basic.py`、`nb.py`，`vectorbt/generic/nb.py`，`tests/test_indicators.py`
- mementum/backtrader `master@b853d7c90b67`：`backtrader/indicators/__init__.py`、`basicops.py`、`smma.py`、`ema.py`、`rsi.py`、`atr.py`、`sma.py`，`tests/test_ind_atr.py`、`tests/testcommon.py`
- freqtrade/freqtrade `stable@5defb92b6064`：`pyproject.toml`、`freqtrade/templates/sample_strategy.py`
- freqtrade/technical `main@07def0dfaeba`：`technical/qtpylib.py`、`technical/vendor/qtpylib/indicators.py`、`technical/util.py`、`pyproject.toml`、`tests/test_indicators.py`
- nardew/talipp `main@f65d5460d61e`：`talipp/indicators/EMA.py`、`RSI.py`
- bukosabino/ta `HEAD@a890410710a6`：`ta/utils.py`
- joshuaulrich/TTR `master@76e5618e4a71`：`R/RSI.R`、`R/ATR.R`
- greyblake/ta-rs `master@ecd65d85def6`：`src/indicators/exponential_moving_average.rs`、`relative_strength_index.rs`
- furechan/mintalib `main@dc86424044d5`：`README.md`、`tests/test_functions.py`；PyPI `mintalib` 0.1.13 元数据
- TA-Lib/ta-lib `main@175556a3a601`：`src/ta_func/ta_RSI.c`、`ta_EMA.c`、`ta_ATR.c`
- OctopusTakopi/toraniko-alpha101 `HEAD@4fc0627d2a72`、nori735/qweave `HEAD@cb65e739ab9d`：仅 `README.md`
- Ditto（只读）：`packages/features/src/ditto_features/expression/codegen/_ts_operators.py`、`_visitor.py`；`docs/research/2026-12-06-ditto-indicator-oracle-dependency.md`

官方文档（均于 2026-12-07 访问）：

- <https://ta-lib.github.io/ta-lib-python/>
- <https://ta-lib.org/api/unstable-period/>
- <https://help.tdx.com.cn/gspt/docs/markdown/redword/functionlist.html>
- <https://vectorbt.pro/features/indicators/technical-indicators>
