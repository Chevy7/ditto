# B59｜两席第三题日 Rank IC、t 值与 ICIR 独立复核

下文私有证据相对本次工作树 `.cache/recheck/`。

**H5 和 H20 屏幕数字都能由本次导出的日 IC 复算，未发现这三项错算。** B 席的 14.74 和 19.43 也能复现。两者分别假设各日独立和每年 252 个独立周期。候选采用 Newey–West 标准误校正多日持有带来的重叠，并用每年 244 个交易日除以有效持有期年化 ICIR。H20 的 t 由独立日算法的 −2.84 变为 −1.21，差异足以影响对信号强度的判断。原图与导出的三列没有交代这些口径，属可复核性缺口。

2026-12-30，冻结候选 `fdab1fcf70b2ce2a11a1eaef7ba38bb48945241a`。仅检查源码、两席记录 `blind/audit1.log` 第 9、26–27 行、原图与日 IC CSV。在隔离目录用标准库逐行独立计算，再以项目的纯函数核对 t 值。未启服务、未修改原件。

## 样本和原图

均为 `ts_pct_change(eq.close, 5)`，中证 800 隔离样本，界面试算范围 2025-11-03 至 2026-06-05。表达式回看固定 5 日，H 指前瞻持有期。三文件日期各自严格递增，无重复、空白或非有限日 IC。首行 `rolling_ir` 为空，该日 `rank_ic` 有效，须纳入。A、B 两份 H20 文件字节完全相同，不能当 260 日。

| 输入与核图 | 日 IC 日期及数量 | 和 / 日均值 / 样本标准差 | 屏幕均值 / t / ICIR |
|---|---|---|---|
| B 席 H5 CSV `blind/runs/run01/B/raw/dl-1-ditto-factor-ic-2026-06-05.csv` · B58 `blind/runs/run01/B/raw/0058.png` | 2025-11-10 至 2026-05-29，145 日 | 52.528746 / 0.362267214 / 0.295943546 | +0.3623 / 10.36 / +8.55 |
| B 席 H20 CSV `blind/runs/run01/B/raw/dl-2-ditto-factor-ic-2026-06-05.csv` · B60 `blind/runs/run01/B/raw/0060.png` | 2025-11-10 至 2026-05-08，130 日 | −10.781555 / −0.082935038 / 0.332935273 | −0.0829 / −1.21 / −0.87 |
| A 席 H20 CSV `blind/runs/run01/A/raw/dl-1-ditto-factor-ic-2026-06-05.csv` · A48 `blind/runs/run01/A/raw/0048.png` · A49 `blind/runs/run01/A/raw/0049.png` · A53 `blind/runs/run01/A/raw/0053.png` | 同 B 席 H20，130 日 | 逐日相同 | −0.0829 / −1.21 / −0.87 |

H5 文件 SHA-256 为 `fda43730f89dc118ea9939d558b5e6ac0bdd94b9ea00b3b9c33f26bb97a50725`。H20 两文件均为 `12c5efb20759c84c6de4e6ab7a3091abfdc17eb63df148d09a31ac9907e384b7`。

按交易日所属月等权平均。H5 三月 22 日 +0.25082645，五月 21 日 +0.25435324。H20 三月 22 日 −0.24545459，五月 6 日 −0.64242433。均与原图三位小数相符。五月 H20 只覆盖前段，不作整月结论。A53 手动排除五月、调整高亮并启用压力曲线后，顶部仍为完整试算样本的统计。

## 复算法与独立数值

[诊断模块第 45 行](../../../packages/features/src/ditto_features/evaluation/practical_diagnostics.py#L45) 取 244。[第 1620–1676 行](../../../packages/features/src/ditto_features/evaluation/practical_diagnostics.py#L1620) 解析有效持有期，在满足横截面要求的日期中仅对有限日 Rank IC 聚合。[第 912–940 行](../../../packages/features/src/ditto_features/evaluation/practical_diagnostics.py#L912) 对 H 大于 1 的情况用 Bartlett 核。对按日期排列的 n 个日值 x，记均值 m、样本标准差 s、残差 rᵢ = xᵢ − m。

1. 独立日基准 t = (m/s)√n，全年 252 期的比率 = (m/s)√252。产品 ICIR = (m/s)√(244/H)，不把 HAC 标准误放入 ICIR 分母。
2. L = min(n−1, max(H−1, floor(4(n/100)^(2/9))))。两组自动项均为 4，故 L 分别为 4、19。
3. γₖ = Σᵢ₌ₖ₊₁…ₙ rᵢrᵢ₋ₖ / n。每阶均除以 n。长期方差 V = γ₀ + 2Σₖ₌₁…ᴸ (1−k/(L+1))γₖ。标准误 SE = √(V/(n−1))，t = m/SE。两个样本 V 均为正。

| H | 独立日 t / √252 比率 | γ₀ / V / SE | 独立复算 HAC t | 复算 ICIR |
|---|---|---|---:|---:|
| 5 | 14.740227 / 19.432131 | 0.086978564 / 0.176025713 / 0.034962849 | 10.361490206 | 8.551259172 |
| 20 | −2.840207 / −3.954381 | 0.109993235 / 0.605363813 / 0.068503597 | −1.210666923 | −0.870077939 |

H5 的 γ₁–γ₄ 依次为 0.047802582、0.015243397、−0.004087681、−0.006147286，权重依次为 0.8、0.6、0.4、0.2。按该公式逐阶求和与直接调用冻结源码的 `_newey_west_t_stat` 在两组均相差不足 10⁻¹²。

[接口](../../../apps/backend/src/ditto_apps/api/routes/factor_lab_routes.py#L183) 与 [前端映射](../../../apps/web/src/features/research/api/factor-lab.ts#L413) 直传均值、ICIR、t 和日序列。[屏幕](../../../apps/web/src/features/research/factor-lab/factor-quadrant-diagnostics.tsx#L613) 分别保留均值四位、t 和 ICIR 两位。[CSV](../../../apps/web/src/features/research/factor-lab/factor-open-research-panel.tsx#L25) 将日 IC 和滚动 IR 各保留六位。[滚动窗口](../../../packages/features/src/ditto_features/evaluation/practical_diagnostics.py#L717) 默认最多 60 日、至少 2 日，末行分别 5.085015 和 −2.122772，不能用来校验全样本 ICIR。

## 舍入和结论边界

令每个日 IC 的导出误差不超过 e = 0.0000005。均值误差不超过 e，样本标准差误差不超过 e√(n/(n−1))。Bartlett 权重矩阵各行绝对和不超过 L+1，中心化误差向量长度不超过 √n e，故 V 的绝对误差不超过 (L+1)(2e√γ₀+e²)。据此分别取分子和分母最不利组合，向外取整得下列保守范围。

| H | t 范围 | ICIR 范围 |
|---|---|---|
| 5 | [10.361432, 10.361548] | [8.551232, 8.551286] |
| 20 | [−1.210681, −1.210652] | [−0.870085, −0.870071] |

均未跨屏幕舍入边界。逐日用同样标准差界检查滚动 IR，加上该列自身六位舍入，H5 的 144 个值和 H20 的 129 个值均落在容许范围。

**签收范围止于这批导出日 IC 到屏幕统计。** 缺逐证券因子、前瞻收益、当时有效成分和过滤后日 IC，无法反推底层逐日横截面是否全对，也不能补齐旧档案缺失的原持有期或证明过滤改善。B58 另有 Q4 +2.49%、Q5 −0.64% 与差值 +3.12 pp 的疑问。[图表逻辑](../../../apps/web/src/features/research/factor-lab/factor-research-questions-panel.tsx#L217) 先用原始收益相减，再将差值和两端各自舍入。两端可容许的差值范围约为 3.12–3.14 pp，当前日 IC CSV 不含未舍入收益，无法单凭差 0.01 pp 判断错算。建议在指标说明中直列有效日数、H、244/H、HAC 阶数，并标清导出列为滚动 IR。
