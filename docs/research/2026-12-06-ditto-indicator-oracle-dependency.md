# 开发期参照依赖的可行性与金样生成方案（local-140）

票据：[local-140](../evidence/734-local-handoff/local-tickets/local-140.md) · 裁决：[local-137](../evidence/734-local-handoff/local-tickets/local-137.md) 第 4 项 · 实施规格：[local-138](../evidence/734-local-handoff/local-tickets/local-138.md) 批次 B1

| 项 | 内容 |
|---|---|
| 日期 | 2026-12-06 |
| 实测环境 | Apple M1（arm64）、macOS 26.6.2、CPython 3.13.14（uv 托管）、uv 0.12.13、polars 1.43.2、numpy 2.5.1 |
| 方法 | 在 `/tmp` 的一次性 uv 项目里复刻仓库 `[tool.uv]` 约束后执行 `uv lock`、`uv sync` 并计算；仓库口径的数值来自只读执行真实 `ditto_features` 代码，不是转写 |
| 约束遵守 | 未修改仓库任何文件（`git status --porcelain` 前后一致，HEAD `c5f7778d`）；未跑仓库测试套件；未运行 gh；未启动服务；临时目录已整体删除。只读执行过仓库 `.venv` 的解释器与 ruff，均带禁写参数且工作目录在临时目录 |
| 标注 | 「实测」指本机实际安装并运行；「查到」指仅来自 PyPI 或 GitHub，来源见附录 B |

## 结论

1. **可行**。TA-Lib（PyPI 名 `TA-Lib`，`import talib`）0.8.4 在本机装上并算出 RSI、MACD、ATR；复刻仓库约束的 `uv lock` 通过；wheel 自带 C 库，只依赖系统库，带 `py.typed`，原生接受 `polars.Series`，不需要 pandas。
2. **放法**。根 `pyproject.toml` 的 `[dependency-groups] dev`，精确钉 `TA-Lib==0.8.4`，由 integrator 更新 `uv.lock`。下载 4.2~5.3 MiB，没有新增传递依赖；CI 成本是 `uv.lock` 变更带来的一轮缓存失效。
3. **口径**。TA-Lib 的 RSI 与 ATR 是 Wilder 平滑，EMA 与 MACD 都以简单平均作种子，窗口含当日。仓库快照的 RSI、ATR 用简单平均，与 TA-Lib 永不收敛（RSI 最大差 25.1，87 行在 50 线两侧翻转）；因子库 `rsi_14` 的公式不是 RSI（实测取值 −660~49）。多喂预热数据只能消除「种子不同」这一类差异。
4. **金样**。42 个算子中 21 个可由 TA-Lib 对账，其余 21 个用 numpy 教科书公式、手算样例和数学性质；容差建议相对 1e-9 加绝对 1e-12。（2026-12-06 更正：原写 23 个，`max2`、`min2` 改按 numpy 逐元素对账，见 4.3。）
5. **风险**。只在 macOS arm64 上验证了运行；缺失值语义两边完全不同，不能靠参照库对账；`set_unstable_period` 是进程级全局状态。

## 1. 仓库约束：仅开发期依赖放哪里

依赖组只有根 `pyproject.toml` 一处，dev 组随 `uv sync` 进入全部 runner，所以参照库应放根 `[dependency-groups] dev`。三个平台都是必需环境，且第三方 sdist 被禁用，候选只要在 cp313 的任一平台缺 wheel，`uv lock` 就会失败。

| 事实 | 值 | 来源 |
|---|---|---|
| Python | `requires-python = ">=3.13,<3.14"`；`.python-version` 为 3.13.14；`.venv/pyvenv.cfg` 为 CPython 3.13.14、uv 0.12.7 | 根 `pyproject.toml`、`.venv/pyvenv.cfg` |
| 依赖组 | 仅根 `pyproject.toml` 的 `[dependency-groups] dev = [...]`；`packages/features/pyproject.toml` 只有生产依赖 | 两个 `pyproject.toml` |
| uv 约束 | `required-version = ">=0.12.7,<0.13"`；`no-build = true`；`environments` 与 `required-environments` 均为 Linux x86_64、macOS arm64、Windows x64；`python-preference = "only-managed"`；index 固定 pypi.org | 根 `pyproject.toml` 的 `[tool.uv]` |
| 锁文件 | 365 个包条目；numpy 2.4.3（linux、win）与 2.5.1（darwin）；polars 1.40.0 与 1.43.2；scipy 1.18.0 已在锁内（传递依赖，仓库源码没有直接 import）；pandas 不在锁内 | `uv.lock` |
| 安装与测试 | `task python-install` 即 `uv sync --locked --all-packages`，未传 `--no-dev`；测试走 `uv run --no-sync pytest`；`task python-environment-check` 即 `uv lock --check --offline` 加 `uv sync --check --locked --offline --all-packages` | `Taskfile.yml` |
| CI runner | 主 CI 为 `ubuntu-latest`，后端测试按文件时长加权分片；深度层为 `macos-15` 与 `windows-2025`，全量时含 `check-backend`；`security.yml` 对 `uv.lock` 做 OSV 递归扫描（fail-closed） | `.github/workflows/` 下 `ci.yml`、`deep-ci.yml`、`security.yml` |
| AGENTS 条款 | 不以 pip、poetry、conda 改环境；lockfile 由 integrator 单写；新增生产依赖需授权（本票已裁决为仅开发期）；数据帧用 Polars | 根 `AGENTS.md` |
| 类型检查 | `pyright.tests.json` 为 basic 模式，`reportMissingTypeStubs` 为 none | 根 `pyright.tests.json` |
| pandas 禁令 | `banned-api "pandas"` 有配置，但 ruff 的 `select` 不含 `TID`。实测 ruff 0.15.11 配合仓库配置，对 `import pandas` 的文件不报 TID252 | 根 `pyproject.toml`；实测 |

## 2. 候选库对比

| 候选 | 最新版与发布日（查到） | 许可 | cp313 三平台 wheel（查到） | `uv lock`（实测） | 本机安装与末值 RSI14、MACD、ATR14（实测） | C 动态库 | 体积 | 判断 |
|---|---|---|---|---|---|---|---|---|
| **TA-Lib**（`talib`） | 0.8.4，2026-12-05 | wheel 内 LICENSE 为 BSD-2-Clause（实测）；C 库为 BSD-3-Clause（查到） | macOS arm64、manylinux x86_64、win_amd64 均有，另有 cp310~cp315 | 通过 | 装上；54.9905667662、1.8692253979、3.2047744925 | 无外部依赖，`otool -L` 只有 `libSystem.B.dylib` | 下载 4.2~5.3 MiB，解压 34 MiB | **推荐** |
| talipp | 2.7.0，2025-09-09 | MIT | 纯 Python wheel | 通过 | 装上；三个末值与 TA-Lib 相同 | 无 | 62 KiB | 可作纯 Python 的第二意见；MACD 与 ATR 的预热段和 TA-Lib 不同 |
| pandas-ta-classic | 0.9.0，2026-10-28 | MIT | 纯 Python wheel | 通过 | 装上，带入 pandas 3.1.2；三个末值与 TA-Lib 相同（ATR 用 `mamode="rma"`） | 无 | pandas 下载 10.7 MiB、解压 53 MiB | 会把 pandas 带进锁文件，不作主参照；MACD 的预热段和 TA-Lib 不同 |
| polars-talib | 0.2.1，2026-10-18 | 元数据未声明 | cp310-abi3，三平台均有 | 通过 | 装上；数值与 TA-Lib 相同（内置 TA-Lib 0.8.1） | 仅系统库 | 下载 3.9 MiB，解压 17 MiB | 与 TA-Lib 同源，不是独立参照 |
| pandas-ta（twopirllc） | 0.4.71b0，2025-09-14 | 未读 | 纯 Python wheel | **失败**：`numba==0.61.2 depends on numpy>=1.24,<2.3` | 未装 | — | — | 不可行 |
| talib-rs | 0.1.2，2026-03-23 | BSD-3-Clause | 仅 cp312（macOS arm64、Windows）与 cp38（Linux） | **失败**：`no wheels with a matching Python version tag (e.g., cp313)` | 未装 | — | — | 不可行 |
| tulipy | 0.4.0，2019-04-11 | LGPL-3.0 | 仅 cp37 Windows | **失败**：`no usable wheels`，源码构建被禁 | 未装 | 需外部 C 库 | — | 不可行 |
| ta（bukosabino） | 0.11.0，2023-11-02 | MIT | 仅 sdist | **失败**：同上 | 未装 | — | — | 不可行 |
| finta | 1.3，2021-04-03 | LGPLv3+ | 纯 Python wheel | 通过 | 装上；54.9905667662、1.8692253979、**3.4979809999** | 无 | 29 KiB | 其 ATR 实为简单平均 TR，不适合作参照 |

补充说明：

- pandas-ta 把 numpy 放宽为 `>=2.0,<3` 后可以解析，但 numpy 被降到 2.2.6，并带入 numba 与 llvmlite，共解析出 12 个条目。
- polars-talib 的多输入函数以 `close` 为宿主列。实测以 `high` 为宿主时 TRANGE 与 ATR 同 TA-Lib 的差为 7.16 与 1.82，改以 `close` 为宿主后差为 0；用错不报错。
- 维护热度（查到 GitHub 页面）：TA-Lib 12.5k stars、81 个 open issue，2026-07 以来发了 8 个版本；talipp 546 stars；pandas-ta-classic 495 stars。
- 参照库之间也有分歧（实测）：TA-Lib 的 `MACD` 线与 pandas-ta-classic、talipp 首行差 7.7e-02，到 1e-6 需要 101 根；talipp 的 ATR 首行差 0.11，需要 171 根。末值都一致。RSI 与 EMA 则在所有行上一致。

| TA-Lib 0.8.4 细节 | 结果（实测，另注者除外） |
|---|---|
| 函数规模 | 250 个函数；没有 COVAR、POW、ABS、SIGN；`MACD` 不接受 `*matype`（改用 `MACDEXT`） |
| unstable period | 默认为 0；`set_unstable_period("RSI", 13)` 后首个有效行从 14 变为 27，数值不变；另有 `UNSTABLE_AUTO_PREC_4` 与 `_8` |
| 输入类型 | float64 的 `numpy.ndarray` 与 `polars.Series`（返回 `polars.Series`）；float32 数组与 Python list 报错。支持 `pandas.Series` 一事只见于源码，未测 |
| NaN 与 null | 官方文档称 NaN 通常会传播到输出末尾（查到）。实测第 200 行置 NaN 后，SMA、EMA、SUM 到第 264 行仍全为 NaN（只检查到这一行）；RSI 不输出 NaN，但第 264 行的数值与无 NaN 时不同；含 null 的 `polars.Series` 输入，输出全为 null |
| 开销 | 600 根上 200 次 RSI、MACD、ATR、SMA 合计 2.5 ms |

## 3. 口径差异

### 3.1 TA-Lib 的精确口径

下表由 numpy 逐值复现后与 TA-Lib 比对得到，全部为实测。行号从 0 起计。

| 指标 | 口径 | 与 numpy 复现的最大差 |
|---|---|---|
| EMA(n) | 第 n−1 行以 SMA（前 n 个值）作种子，之后按 `prev + (x − prev)·2/(n+1)` 递推 | 2.8e-14 |
| RSI(n) | 涨幅与跌幅分别做 Wilder 平滑，种子为前 n 个价格差分的简单平均，位于第 n 行；等价于 `RMA(gain)` 与 `RMA(loss)` | 4.3e-14 |
| ATR(n) | 等于 `RMA(TRANGE, n)`；TRANGE 首行为 NaN，种子为前 n 个 TR 的简单平均 | 1.8e-15 |
| MACD(12, 26, 9) | 快慢线在第 25 行同时起步，种子分别是 SMA(close[14..25]) 与 SMA(close[0..25])；信号在第 33 行以 SMA(macd[25..33]) 作种子后做 EMA(9)。`MACDEXT(EMA, EMA, EMA)` 与 `MACD` 完全相等。注意 TA-Lib 自己的 `EMA(12) − EMA(26)` 与 `MACD` 线首行差 7.7e-02，到 1e-6 需要 101 根 | 2.8e-14 |
| STDDEV、VAR | 总体口径（ddof=0） | 与 pandas-ta-classic 的 ddof=0 差 1.8e-12 |
| 窗口 | 所有滚动函数含当日（短序列实测 MAX、MIN、SMA、DONCHIAN、WILLR、STOCH） | — |

### 3.2 指标级对照

| 指标 | 仓库快照 `service.py`（含当日） | 仓库因子库（表达式，`ts_*` 不含当日） | 与 TA-Lib 对账（实测） |
|---|---|---|---|
| RSI | 最后 14 个价格差分的涨跌幅各自简单平均；`loss == 0` 时返回 100 | `100 − 100 / (1 + ts_mean(returns_1, 14) / ts_mean(abs(returns_1), 14))`，其中 `returns_1` 是百分比收益 | 快照最大差 25.12、平均 6.31，87/586 行翻转，不收敛；因子库取值 −659.96~48.58，278/585 行为负，不收敛 |
| ATR | 最后 14 个 TR 的简单平均 | `ts_mean(tr, 14)` | 快照平均相对差 5.58%、最大 25.5%，不收敛 |
| MACD 线 | EMA 首值作种 | `ts_ema(close, 12) − ts_ema(close, 26)`，`ewm_mean` 默认 `adjust=True` | 末值相同（1.8692253979）；快照首行差 0.593，因子库首行差 1.103 |
| 信号线 | EMA(9) 作用于 MACD 线，种子为 macd[0]，即 0 | `ts_ema(macd, 9)`，再错开 1 行 | 快照首行差 1.004；因子库错开 2 行后首行差 1.490 |
| MACD 柱 | `macd − signal` | `macd − macd_signal`，两项的错位分别是 1 行与 2 行 | 因子库不收敛，末行差 0.176 |
| 历史波动率 | 20 个简单收益的总体标准差（ddof=0）乘 √252 | `ts_std(returns_1, n)`：ddof=1，未年化 | 快照与 `STDDEV(ROCP(close, 1), 20) × √252` 全部行差不超过 5.6e-16；因子库差一个 √(20/19) 因子 |
| EMA | 首值作种 | `shift(1)` 加 `ewm_mean(span)` | 快照首行差 1.12（span 12） |
| Donchian、相对成交量 | 窗口不含当日 | — | Donchian 在 TA-Lib 含当日，按 MAX、MIN 的方式错开 1 行；RVOL 的基线同样不含当日，580 行差为 0 |
| 布林带 | — | `ts_mean ± 2 · ts_std`（ddof=1） | 换算 ddof 后差 3.8e-12 |
| CCI、Williams %R | — | `ts_mean`、`ts_max`、`ts_min` 不含当日，而 `close` 含当日 | 错开 1 行后，CCI 最大差 225.5；Williams %R 在 586 行里 0 行一致 |
| Choppiness、VWAP | — | `ts_sum`、`ts_max` 不含当日 | Choppiness 与 `CHOP / 100` 差 2.2e-16；vwap_20d 与滚动 `SUM(TP·V, 20) / SUM(V, 20)` 差 1.4e-13 |

嵌套的时序算子每层各错开 1 行。`macd_hist` 在 T 行等于 `MACD(T−1) − signal(T−2)`，与标准的 `MACD(T) − signal(T)` 差了两处错位；`cci_20` 的首个有效行因此落在第 40 行。

### 3.3 算子级对账结果

| 算子 | TA-Lib 参照 | 对齐步骤 | 对齐后的最大差（实测） |
|---|---|---|---|
| ts_mean、ts_sum | SMA、SUM | 错开 1 行 | 1.6e-13、3.2e-12 |
| ts_max、ts_min、ts_median | MAX、MIN、MEDIAN | 错开 1 行 | 0 |
| ts_std、ts_var | STDDEV、VAR | 错开 1 行，分别乘 √(20/19) 与 20/19 | 不换算时最大差 0.35 与 9.57；比值在所有对齐行上恒等于这两个常数 |
| ts_delta、ts_pct_change | MOM、ROCP | 同行 | 0、1.1e-16 |
| ts_corr | CORREL | 错开 1 行 | 4.4e-13 |
| ts_decay_linear | WMA | 错开 1 行 | 1.1e-12 |
| ts_argmax、ts_argmin | MAXINDEX、MININDEX | 错开 1 行，再减去窗口起点 T−14 | 0 |
| ts_rank | PERCENTRANK(n−1) | 错开 1 行，按 `(PERCENTRANK13 × 13 + 1) / 14` 换算，仅无并列时成立 | 1.1e-16 |
| ts_ema | EMA | 错开 1 行；种子与 `adjust` 都不同 | 首行差 1.27（span 12） |
| ts_cov | 无 COVAR，改用 numpy 滑窗 `np.cov(ddof=1)` | 同行 | 8.2e-08（相对 2.6e-14） |

### 3.4 对齐所需的做法

下表是各口径与 TA-Lib 的绝对差最后一次超出容差的行号，从 0 起计；此后的所有行都在容差以内。价格量级约 100。

| 序列 | 口径 | 首个可比行差 | 到 1e-6 | 到 1e-9 |
|---|---|---|---|---|
| RSI14 | Wilder，SMA 种子（TA-Lib 口径） | 0 | 首行起 | 首行起 |
| RSI14 | Wilder，首值种子 | 7.80 | 220 | 318 |
| ATR14 | Wilder，SMA 种子 | 0 | 首行起 | 首行起 |
| ATR14 | Wilder，首值种子 | 0.363 | 186 | 279 |
| EMA12 | 首值种子（快照现状） | 1.12 | 94 | 135 |
| EMA26 | 首值种子 | 1.19 | 206 | 296 |
| ts_ema 12、26 | `adjust=True`，错开 1 行 | 1.27、1.71 | 100、231 | 142、313 |
| MACD 线、信号线 | 快照现状 | 0.593、1.004 | 206、211 | 296、301 |
| 因子库 macd、macd_signal | 错开 1 行与 2 行 | 1.103、1.490 | 231、237 | 313、320 |
| 理论值 | 种子差按 (1−α)^t 衰减 | — | EMA12 83，EMA26 180，Wilder14 187，Wilder20 270 | 125、270、280、405 |

1. **RSI 与 ATR**：改成 Wilder 平滑并以简单平均作种子，就能逐值对齐，不需要预热。表达式语言现在没有这种递归算子：`ts_ema` 的系数是 2/(n+1)，种子也不同。可选的做法是新增递归算子，或把这两个因子改成 `computation_type="python"`（与 `kdj_k` 同类）。Wilder(n) 与 EMA(span = 2n−1) 的平滑系数相同，这是数学恒等式，未单独实测，两者仍差在种子与 `adjust` 上。
2. **MACD**：快照路径把快慢线的种子移到第 25 行、信号的种子移到第 33 行；或者保留首值种子，但保证有 320 根以上历史，并接受这段与参照不同。表达式路径要先修嵌套错位。
3. **EMA**：`ts_ema` 需要显式写 `adjust=False` 并校正种子。闭式校正式为 `EMA_sma(t) = EMA_first(t) + (SMA_n − EMA_first(n−1)) · (1−α)^(t−n+1)`，numpy 与 Polars 两种写法与 TA-Lib 的差都不超过 1.4e-13。
4. **滚动类**：保留左闭窗口，对账时统一按 `repo[T]` 对 `TA-Lib[T−1]`。ddof=1 是仓库口径，换算参照即可。
5. **波动率**：快照口径已经与 TA-Lib 一致。因子库 `volatility_n` 是另一种口径，按 local-138「两处同一定义」的要求需要二选一。
6. **保留首值种子时的比较起点**：按 `1.3 × ceil(log(rtol) / log(1−α))` 估算，12、26、9 与 14 窗口约 350 根，20 窗口的 Wilder 口径约 530 根。

## 4. 金样方案

### 4.1 文件与元数据

仓库已有独立 JSON 金样的先例（`apps/backend/tests/unit/cli/backfill_cli_face_golden.json`，用 `Path(__file__).with_name(...)` 读取）。建议新建 `packages/features/tests/fixtures/oracle/`，放一个清单、一份输入和每个用例一个数据文件。对账测试只读文件，不调用 talib；另设一个重算校验测试（见 4.6）。

```json
{
  "schema_version": 1,
  "id": "snapshot.daily.rsi",
  "oracle": {"name": "TA-Lib", "version": "0.8.4", "function": "RSI",
             "kwargs": {"timeperiod": 14}, "unstable_period": 0},
  "input": {"id": "ohlcv-synthetic-a", "sha256": "…", "n": 600},
  "subject": {"entry": "ditto_features.technical_analysis.service:rsi_value",
              "spec": {"rsi_window": 14}},
  "alignment": {"shift_rows": 0, "transform": "none", "compare_from": 14},
  "tolerance": {"rtol": 1e-9, "atol": 1e-12},
  "mutations": ["wilder-to-simple-average", "alpha-1/(n-1)"],
  "generated_at": "2026-12-06",
  "generator": "scripts/dev/gen_indicator_oracle.py",
  "values": {"length": 600, "first_valid": 14, "data": []}
}
```

输入用固定种子的合成 OHLCV，600 根，连续且没有缺失。另备三组特殊输入：平盘（跌幅为 0）、含并列价、含跳空。`values.data` 以 JSON number 保存，预热期记为 null，长度必须等于输入行数。

### 4.2 容差

判据为 `abs(a − e) ≤ atol + rtol × abs(e)`，必须用相对容差，因为 ts_cov 的量级在 1e5 以上。

| 依据（实测） | 数值 |
|---|---|
| 同口径独立实现之间的差 | RSI 与 EMA：TA-Lib 对 pandas-ta-classic、talipp、numpy 复现不超过 5.7e-14。ATR：对 pandas-ta-classic 与 numpy 复现不超过 2.7e-15。STDDEV 1.8e-12，CORREL 4.2e-13，TSF 3.5e-12 |
| 仓库滚动算子错位后的差 | 不超过 3.2e-12（ts_sum，量级约 2600）；相对差不超过约 1e-12 |
| 建议 | rtol 1e-9，atol 1e-12，留约 3 个数量级余量；跨平台若有 1e-12 级抖动，放宽到 1e-8 仍够用 |
| 递归指标 | 种子相同则逐值比较；种子不同时 `compare_from` 取 3.4 节的估算值 |

### 4.3 42 个算子的参照来源

| 算子（数量） | 参照 | 对齐与备注 |
|---|---|---|
| ts_mean、ts_sum、ts_max、ts_min、ts_median（5） | TA-Lib | 错开 1 行 |
| ts_delta、ts_pct_change（2） | TA-Lib MOM、ROCP | 同行 |
| ts_corr、ts_decay_linear（2） | TA-Lib CORREL、WMA | 错开 1 行。pandas-ta-classic 的 `wma(asc=False)` 与 TA-Lib 的 WMA 结果不同（实测），换它之前先确认 `asc` 的方向 |
| ts_std、ts_var（2） | TA-Lib STDDEV、VAR | 错开 1 行，做 ddof 换算 |
| ts_argmax、ts_argmin（2） | TA-Lib MAXINDEX、MININDEX | 错开 1 行，换算索引原点 |
| ts_rank（1） | TA-Lib PERCENTRANK(n−1) | 仅无并列时可用。并列用平均秩的手算样例，Polars 默认即平均秩（实测） |
| ts_ema（1） | TA-Lib EMA | 种子与 `adjust` 对齐后逐值比较 |
| log、log10、floor、ceil、exp、sqrt（6） | TA-Lib LN、LOG10、FLOOR、CEIL、EXP、SQRT | 有限值上差不超过 2.3e-13；负数开方得 NaN、`log(0)` 得 −inf，两边一致 |
| ts_delay、ts_count、ts_cov（3） | 手算，或 numpy 滑窗 | TA-Lib 没有对应函数 |
| abs、sign、log2、power、max2、min2（6） | numpy，其中 `maximum`、`minimum` 为逐元素 | TA-Lib 0.8.4 没有前四个函数。它的 MAX、MIN 是单列滚动极值，不能对账 `max2`、`min2`（2026-12-06 更正）。只在没有 NaN 的输入上比：Polars 对 null 取另一侧，对 NaN 的结果与参数位置有关 |
| round、clip、if_else、coalesce（4） | 手算样例 | 实测 Polars 与 numpy 的 `round` 在半整数处都舍入到偶数；null 语义各不相同 |
| price_yield（1） | 手算 | 仓库特有 |
| cs_rank、cs_scale、cs_zscore、cs_demean、cs_winsorize（5） | 按日截面手算，或 `scipy.stats.rankdata` | 性质：cs_demean 的均值为 0，cs_scale 的绝对值和为 1，cs_rank 落在 1/n 与 1 之间 |
| group_rank、group_zscore（2） | 同上，按组 | 性质：组内均值为 0 |

指标级可对账的有 RSI、ATR、TR、MACD 三线、波动率、EMA、SMA、布林带、CCI、WILLR、STOCH、KDJ、CHOP、DONCHIAN、RVOL、OBV、SUPERTREND。scipy 1.18.0 已在锁内，若直接使用应在 dev 组显式声明。

### 4.4 变异确认

下表的变异施加在按 TA-Lib 口径写的 numpy 复现代码上，仓库代码没有改动。它说明的是「金样加容差」对各类变异的检出余量；落地时要对仓库源码再做一次。

| 变异 | 最大差 | 平均差 | 超出 1e-6 相对容差的行数 |
|---|---|---|---|
| RSI：简单平均代替 Wilder | 25.1 | 6.32 | 585/586 |
| RSI：分母用绝对收益 | 39.6 | 17.9 | 586/586 |
| RSI：数值减半 | 42.9 | 25.8 | 586/586 |
| RSI：平滑系数用 1/(n−1) | 1.65 | 0.54 | 585/586 |
| RSI：百分比收益代替价格差分 | 1.49 | 0.57 | 586/586 |
| RSI：错开一行 | 14.1 | 3.49 | 585/586 |
| RSI：首值种子 | 7.91 | 0.22 | 160/586 |
| ATR：简单平均 | 1.21 | 0.18 | 585/586 |
| ATR：平滑系数用 1/(n−1) | 0.091 | 0.015 | 585/586 |
| MACD 线：首值种子（快照现状） | 0.593 | 0.015 | 180/567 |
| 信号线：首值种子 | 1.00 | 0.023 | 184/567 |
| MACD 柱：两项错位（因子库现状） | 1.31 | 0.30 | 565/565 |
| 波动率：ddof=1 | 0.0100 | 0.0070 | 580/580 |
| 波动率：年化因子用 250 | 0.0015 | 0.0011 | 580/580 |

种子类变异只在前 160~184 行可见，所以金样必须覆盖预热段，不能只比末值。落地步骤：

1. 生成金样时同时产出变异清单，每个金样至少对应一个变异。
2. 增加一个金样自检测试：对参照实现做清单里的单点变异，断言它与金样的差超过容差。仓库已有同类先例 `test_reference_catches_missing_pit_shift`。
3. 提交前对仓库源码做一次真实变异（改一个系数、去掉一个 `shift(1)`、换 ddof），确认对应测试变红后还原，把命令与结果写进 PR。

### 4.5 避免参照与被测同构

1. 生成器只依赖 talib、numpy 与输入数据，不 import `ditto_features`，也不用 Polars 的 `rolling_*` 与 `ewm_mean`。
2. 测试只读金样文件，与生成器共享的只有输入数据。
3. 写盘之前先让两个独立实现互相对账：TA-Lib 对 numpy 教科书公式。talipp 无依赖、62 KiB，可作第三个意见；不加它时，numpy 公式就是第二实现。
4. 每个指标配一个 5~8 个数的手算样例，算式写在用例旁。现有快照测试的 RSI 样例里最后三个变化全是上涨，期望值 100，分不出 Wilder、简单平均和错误公式。
5. 现有 `test_expression_time_series_crosscheck_unit.py` 的参照与被测是同一段 Polars 表达式；`TestTsEma` 只断言非空与单调，这些断言对任何 `span` 都成立。这类测试保留，但不计入外部对账。
6. 金样与 `uv.lock` 一样由 integrator 单写；重新生成必须与口径变更同 PR，并更新 `generated_at` 与参照版本。

### 4.6 实施顺序

1. dev 组加 `"TA-Lib==0.8.4"`，由 integrator 执行 `uv lock` 与 `task python-environment-check`。
2. 写生成器与输入文件，产出金样和变异清单。
3. 配一个重算校验测试：CI 里按元数据用 talib 重算，要求与金样文件逐值一致，防止金样被手改或与所钉版本脱节。
4. 先让金样对现有实现跑一遍，把差异清单作为 B1 的基线，再按 3.4 节改实现。
5. 给 `required_suite_evidence` 加两条断言：金样套件的用例数等于清单条目数，跳过数为 0。

## 5. 风险与降级

| 风险 | 依据 | 对策 |
|---|---|---|
| 只在 macOS arm64 验证了运行 | Linux x86_64 与 Windows x64 只验证到 lock 可解析、wheel 存在 | 首个 PR 在三类 runner 上跑通后再合并，并把各平台实测的最大相对差记入金样元数据 |
| Python 升级后没有 wheel | 三平台都是必需环境，且禁止源码构建 | `uv lock` 会直接失败，属于显式阻断；0.8.4 已有 cp314 与 cp315 wheel |
| macOS runner 缺动态库 | #567 的 lightgbm 先例 | TA-Lib 只依赖 `libSystem`，不涉及 Homebrew 路径 |
| API 变动频繁 | 2026-07 以来 8 个版本；0.8 去掉了 `MACD` 的 `matype` 参数与 Abstract 入口，没有 COVAR、POW、ABS、SIGN | 精确钉版；升级时重新生成金样，并要求新旧差在容差以内 |
| 参照库之间也有分歧 | MACD 的种子各家不同，TA-Lib 自己的 `MACD` 与 `EMA` 也不同（见第 2、3.1 节） | 金样以 TA-Lib 为唯一写盘来源，其它库只作交叉意见；分歧项在元数据的 `alignment` 里写明 |
| 指标改名或换口径后金样失真 | 快照路径与表达式路径现在是两套定义 | 金样按 `subject` 的入口与参数寻址，口径变更必须重新生成 |
| 进程级全局状态 | `set_unstable_period` 改的是全局设置 | 生成器开头断言它为 0；测试用 function 级 fixture 还原 |
| 缺失值语义不同 | TA-Lib 遇 NaN 会污染后续输出（文档称传播到末尾）；Polars 跳过 null，但浮点 NaN 会污染 `ewm_mean`（实测） | 金样输入不含缺失；缺失、停牌、并列价另用手算样例与性质测试 |
| OSV 与许可 | 新包会进入 `uv.lock` 的递归扫描 | PyPI 的 `vulnerabilities` 字段为空；许可为 BSD-2 与 BSD-3 |
| CI 成本 | `setup-uv` 的缓存键包含 `uv.lock` | 合并当次所有 Python job 的缓存失效一轮；之后每个 runner 多装一个包：macOS arm64 4.33 MiB，Linux x86_64 5.29 MiB，Windows x64 4.17 MiB（查到）；调用开销为毫秒级（实测） |
| 降级 | — | 不用 `importorskip`。对账测试不依赖 talib，总会运行；重算校验测试导入失败就让用例失败并给出明确信息。用例数与跳过数纳入 `required_suite_evidence` 核验。若维护者要本机可选安装，再加显式环境变量开关，跳过数仍须上报 |

## 6. 没查到的事项

| 事项 | 说明 |
|---|---|
| Linux 与 Windows 上的运行结果 | 未实测 |
| TA-Lib 0.8.3.post1 及更早版本的运行 | 0.8.3.post1 的三平台 wheel 齐全（查到），未实测运行；0.8.4 发布才一天 |
| 仓库测试在引入 TA-Lib 后在 Windows x64 上的类型检查与分片归属 | 未验证 |
| 跨平台浮点一致性 | 未测；容差余量是按本机独立实现之间的差推出来的 |
| 通达信等行情软件的口径 | 未取文档或源码核实；本报告的参照口径只到 TA-Lib 为止 |
| TA-Lib 仓库的最近提交日期与响应速度 | GitHub API 匿名限额已满（HTTP 403），页面抓取只得到 stars、许可证与 open issue 数 |
| 发布流程的后端 SBOM 是否包含 dev 组 | 未读 `release.yml` 的 SBOM 生成细节，参照库是否会进发布制品待确认 |
| pandas-ta 原版与 polars-talib 的许可证文本 | 未读 |
| scipy 的许可证 | scipy 1.18.0 在锁内属实，许可证未查 |
| uv 默认安装 dev 组的文档依据 | 依据只有 `Taskfile.yml` 未传 `--no-dev`，未取 uv 文档 |
| `kdj_k`、`kdj_d`、`supertrend`、`obv_ma20` 的 Python 实现 | 票面未要求，未读；TA-Lib 有 KDJ、SUPERTREND、OBV 可对账 |
| 全平盘输入下的 RSI | 仓库返回 100.0；TA-Lib 的输出未测 |
| 真实行情下的并列价与缺失 | 只用了合成数据；并列价只做了 12 个数的手算样例 |

## 附录 A：实测命令与输出要点

所有命令都在 `/tmp` 的一次性目录里执行，缓存目录也指向该目录，结束后整体删除。`uv lock` 与 `uv sync` 的形态为 `cd <探针项目> && UV_CACHE_DIR=<临时缓存> uv lock --python <uv 托管的 3.13.14>`；探针项目的 `pyproject.toml` 复刻了仓库 `[tool.uv]` 的六项配置，index 一项没有复刻。

| 目的 | 命令要点 | 输出要点 |
|---|---|---|
| TA-Lib 解析与安装 | 同上，`uv sync --locked` | `Resolved 5 packages`；`+ ta-lib==0.8.4`；下载 4.3 MiB |
| 其它候选解析 | 同上，逐个候选 | pandas-ta、talib-rs、tulipy、ta 失败，报错原文见第 2 节；pandas-ta-classic、talipp、polars-talib、finta 通过 |
| 计算 RSI、MACD、ATR | `python -I probe_talib.py` 等 | 末值见第 2 节 |
| 动态库依赖 | `otool -L …/talib/_ta_lib.cpython-313-darwin.so` | 只有 `/usr/lib/libSystem.B.dylib` |
| 仓库口径数值 | `cd <临时目录> && <仓库>/.venv/bin/python -I -B collect_repo.py` | 只读执行 `TechnicalAnalysisService().analyze` 与 `ExpressionCompiler().compile`，结果写入临时目录 |
| 口径与变异对比 | `python -I compare.py`、`compare2.py`、`compare3.py`、`compare4.py` | 第 3 节与 4.2、4.4 节的全部数字 |
| pandas 禁令 | `<仓库>/.venv/bin/ruff check --no-cache --config <仓库>/pyproject.toml <临时文件>` | 含 `import pandas` 与 `import talib` 的文件只报 D103，没有 TID252 |
| 仓库未改动 | `git --no-optional-locks status --porcelain` 前后比对 | 输出逐行一致 |

本机的 uv 全局配置指向清华镜像，探针经镜像下载；仓库 `uv.lock` 指向 pypi.org。wheel 的文件名与大小已同 PyPI 元数据核对，哈希未逐一比对。

## 附录 B：来源

| 来源 | 用途 |
|---|---|
| <https://pypi.org/pypi/TA-Lib/json> | 版本、发布时间、wheel 矩阵、依赖、`vulnerabilities`、项目描述中的 unstable period 与 NaN 说明 |
| `https://pypi.org/pypi/<包名>/json`，逐个查询 pandas-ta、pandas-ta-classic、talipp、polars-talib、talib-rs、tulipy、ta、finta | 其它候选的版本、发布时间、wheel 矩阵、许可声明 |
| <https://raw.githubusercontent.com/TA-Lib/ta-lib/main/LICENSE> | TA-Lib C 库许可（BSD-3-Clause） |
| <https://github.com/TA-Lib/ta-lib-python>、<https://github.com/nardew/talipp>、<https://github.com/xgboosted/pandas-ta-classic> | stars、许可证、open issue 数 |
| 仓库内 `pyproject.toml`、`uv.lock`、`.venv/pyvenv.cfg`、`Taskfile.yml`、`.github/workflows/`、`pyright.tests.json`、根 `AGENTS.md` | 第 1 节的仓库约束 |
| 仓库内 `packages/features/src/ditto_features/` 下的 `technical_analysis/service.py`、`technical_analysis/series.py`、`factors/technical.py`、`factors/primitives.py`、`expression/registry.py`、`expression/codegen/` | 第 3 节的仓库口径 |
