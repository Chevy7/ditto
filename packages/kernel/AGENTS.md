# Kernel 包指南

## 定位与依赖

跨包共享的领域原语、值对象和 Protocol。不得依赖任何其他 Ditto 包或第三方库，不得执行 I/O。

## 关键不变量

- 新类型仅在跨至少两个包复用、行为稳定且具纯值语义时进入 kernel。
- frozen value object 只允许无副作用、无 I/O 的纯计算属性。
- barrel 保持窄小；低频符号从叶模块导入，禁止用 re-export 隐藏依赖。
- 新增共享契约需说明提供者、消费者和机器依赖边界，遵循下方边界标准。

## 共享契约说明

- 事前定量参考价：`MarketSnapshot.sizing_reference`、`SizingReference`、`SizingPriceField`（`ditto_kernel.trading`）。提供者是回测的两条行情装配，即 `ditto_backtest.data_feed` 与 application 层的冻结研究行情适配器；消费者是 `ditto_execution` 的计划器与 `target_diff`，以及 `ditto_risk` 的盘前估值。是否启用由回测引擎按引擎版本决定，kernel 不判断版本；Paper 不传该字段，沿用执行价。「参考价可用」只在 `MarketSnapshot.sizing_price` 一处判定。
- 双时相业务时钟：`QueryClock`、`QueryPhase`、`PRE_OPEN`、`POST_CLOSE`（`ditto_kernel.query_clock`，仅叶模块导入）。定义全序关系 `PRE_OPEN(D) < POST_CLOSE(D) < PRE_OPEN(D+1)`，缺省或非法参数 fail-closed、禁止隐式回退本机 `date.today()`。提供者为 `ditto_apps` HTTP/CLI 入口与工作台前端查询参数；消费者为 `ditto_data.lake.query_service`、`ditto_application` 查询/调度服务与回测/因子 PIT 读取边界。
- 标的微观交易结构与手数离散化：`InstrumentMicrostructure`、`round_order_quantity`、`resolve_instrument_microstructure`（`ditto_kernel.microstructure`）。唯一定义主板/创业板（`100+100`）、科创板（`200+1`）、北交所（`100+1`）、ETF（`100+100`）与可转债（`10+10`）的最小买单量、递增步长、零股清零与最小价位；消费者覆盖 `ditto_risk`、`ditto_execution`、`ditto_backtest` 与 `ditto_application`。
- 只读证券主档、静态档案与交易日历协议：`ReferenceReaderPort`、`InstrumentMasterRow`、`InstrumentSummary`、`ReferenceAssetClass`（10 类正交品类）、`MarketRegion`、`ETFProfileRow`、`CBProfileRow`、`FuturesProductRow`、`TaxonomySectorRow`（`ditto_kernel.reference`，仅叶模块导入）。提供者为 `ditto_data.reference.ReferenceStore`（`reference.sqlite v3`）；`first_trading_day_strictly_after` 与 `O(1)` 主档/扩展档案快照只读方法供 `ditto_data`、`ditto_features`、`ditto_backtest`、`ditto_application` 与 `ditto_apps` 只读注入，无需感知数据湖水位或主档写入接口（依赖边界由 `tach.toml` 强制校验）。
- 跨领域纯标量与时间不变量校验原语：`finite_float`、`require_unpadded_text`、`require_utc_datetime`、`require_calendar_date`（`ditto_kernel.scalars`，仅叶模块导入）。纯标准库零 I/O 边界校验（拒绝 `bool` 伪装数值、超大整数溢出、无偏移伪时区 `tzinfo` 与 `datetime` 子类混充日历日），供 `ditto_analysis`、`ditto_features` 与 `ditto_application` 跨包复用。

## 验证与参考

- `uv run --no-sync pytest packages/kernel/tests`
- `task arch-check`
- [边界标准](../../docs/architecture/boundaries-and-abstraction-standards.md)
