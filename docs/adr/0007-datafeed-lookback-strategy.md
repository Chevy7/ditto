# ADR 0007: 回测引擎 DataFeed 数据加载策略

> 2026-11-17 按 local-050 更新：保留预热与引擎步进分离，用固定发布中的实际交易日历替代近似覆盖承诺。

**状态**: 已接受
**日期**: 2026-04-13（2026-11-17 修订）
**决策者**: 架构团队
**相关 ADR**: [ADR 0003](0003-data-storage-strategy.md), [ADR 0006](0006-hybrid-plane-v2-accepted-deviations.md)

---

## 背景

因子表达式需要历史数据窗口（lookback）来计算指标值。例如：

- `rs(close, 20)` 需要前 20 个交易日收盘价
- `ts_mean(volume, 60)` 需要前 60 个交易日成交量
- Regime 检测（MomentumIndicator）需要额外 60 日默认 lookback

回测引擎按交易日步进（EngineLoop），若 DataFeed 仅加载 `config.start_date` 之后的数据，则回测首 N 日（N = max_lookback）的因子值全部为 null。这导致：

| 问题 | 影响 |
|------|------|
| **首 N 日因子缺失** | 信号、评分、排序全部为空，前 N 个换仓日无法产生有效订单 |
| **策略收益低估** | 首段空白期的 NAV 平坦，拉低整体收益指标 |
| **冷启动不可控** | lookback 大小随策略配置变化，用户无法预测"热身期"长度 |

---

## 决策

### 决策 1：固定发布，按实际交易日历计算预热范围

应用构建器从策略编译结果取得最大 lookback，并结合 knowledge lag，在同一发布版本的交易日历中定位预热起点。DataFeed 读取预热至请求结束的必要输入，真实覆盖不足时拒绝，不将 `max_lookback * 2` 日历日近似当成已经满足交易日要求。

价格、复权、停牌估值锚、公司行为、成员/上市区间及实际依赖的财务必须来自同一固定输入组合。价格策略不强制加载无关财务；财务修订仍按每个决策的可知截止和实体筛选。预热范围可以早于正式执行事实的必需起点，但交易窗内的执行事实不得缺失；预热中的缺格也不能冒充有效行情天数。

规范准备只为交易窗及其前一实际交易日构造执行估值，前一日作为首日价格/复权校验的基线。更早预热保留真实报价及复权来源，不要求停牌日合成报价。公司行动除交易窗内事件外，还纳入实际停牌估值区间 `valuation_date < ex_date <= trade_date` 所需的旧事件，并保持完整事实与会计校验；不因只用于估值而猜测日期或放宽税务模型。原始覆盖及历史成员不随执行窗口缩减。

显式准备阶段承担来源裁决和发布业务检查；正常请求不下载、不重新解释全部源历史。缺少版本、日期覆盖、warmup 或必需依赖时提示先准备数据。逐 run scratch 不再作为规范消费的必要前置；源构建 scratch 仍私有且完成后回收。

### 决策 2：EngineLoop 步进区间不变

`EngineLoop.run()` 从 DataFeed 获取完整交易日列表后，过滤到 `config.start_date` 之后：

```python
# packages/backtest/src/ditto_backtest/engine.py

days = self._data_feed.trading_days()
trading_days = [d for d in days if d >= self._config.start_date]
```

引擎仅步进用户配置的回测区间，不受 DataFeed 数据加载起点影响。

---

## 后果

### 积极面

- **因子预热问题解决**：回测首日即可获得完整的因子值，信号生成正常
- **引擎步进区间不变**：用户配置的 `start_date` / `end_date` 语义不变
- **自适应 lookback**：根据策略编译结果动态计算，无需用户手动指定
- **固定输入**：同一运行的预热与交易区间不受当前发布指针切换影响。

### 消极面

- 额外历史窗口与完整性校验有实际 I/O 成本，必须在冷加载预算中度量。
- 日历、估值锚或成员证据不足时会明确拒绝，不能靠扩大自然日估算或缩池掩盖。

---

## 考虑的替代方案

### 方案 A：用户手动指定 warm-up 期

在 `CreateBacktestRunRequest` 中添加 `warmup_days` 参数。

**拒绝理由**：增加 API 复杂度；用户需理解因子 lookback 语义才能正确设置；容易遗漏或设置错误。

### 方案 B：DataFeed 接口增加 lookback 参数

修改 `DataFeed.__init__` 接受 `lookback_days` 参数，内部自动扩展。

**拒绝理由**：DataFeed 是 Engine 层协议，lookback 是 App 层编排关注点。将编排逻辑下沉到 Engine 层违反分层原则。

### 方案 C：引擎内部跳过首 N 日

EngineLoop 自动跳过前 `max_lookback` 个交易日，不生成订单。

**拒绝理由**：改变了用户配置的 `start_date` 语义 — 用户期望从 `start_date` 开始计算收益，而非跳过。

---

## 相关决策

- [ADR 0003 - Data Storage Strategy](0003-data-storage-strategy.md)：数据加载依赖 Parquet 存储的高效列读取
- [ADR 0006 - Hybrid Plane v2 已接受偏离 D4](0006-hybrid-plane-v2-accepted-deviations.md)：DataProvider 位于 Data 层，Engine 层通过 Protocol 解耦

---

**文档版本**: 2.0
**最后更新**: 2026-11-17；全部消费者迁移与验收状态见 local-050。
