import { InstrumentAutocomplete, type InstrumentAutocompleteOption } from "@/components/data";
import { DittoCheckbox } from "@/components/ui/ditto-checkbox";
import { useInstrumentSearchOptions } from "@/entities/instrument";
import { instrumentFallbackLabels } from "@/lib/instrument-label";
import type { StrategySpecResponse } from "../api/strategy";

const INPUT_CLASS =
	"h-8 w-full rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-canvas) px-2 font-data text-xs text-(--text-primary) disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-(--border-focus)";

export interface StrategyStudioExecutionBlocksProps {
	readonly draft: StrategySpecResponse;
	readonly isDraft: boolean;
	readonly diffBlocks: ReadonlySet<string>;
	readonly patchDraft: (updater: (prev: StrategySpecResponse) => StrategySpecResponse) => void;
}

export function StrategyStudioExecutionBlocks({
	draft,
	isDraft,
	diffBlocks,
	patchDraft,
}: StrategyStudioExecutionBlocksProps) {
	const defensiveAssetId = draft.regime.defensive_asset_instrument_id ?? null;
	const defensiveSelectedOption: InstrumentAutocompleteOption | null = defensiveAssetId
		? { instrumentId: defensiveAssetId, ...instrumentFallbackLabels(defensiveAssetId) }
		: null;
	const defensiveInstrumentSearch = useInstrumentSearchOptions(
		defensiveSelectedOption ? [defensiveSelectedOption] : [],
		isDraft,
	);

	const blockClass = (blockName: string) =>
		`space-y-2.5 border-t pt-3 ${diffBlocks.has(blockName) ? "border-t-2 border-(--brand-accent)" : "border-(--border-subtle)"}`;

	return (
		<>
			<section aria-label="Block 3 宏观与择时滤网" className={blockClass("regime")}>
				<div className="flex items-center justify-between">
					<h2 className="text-sm font-semibold text-(--text-primary)">
						3. Regime &amp; Exit Overlay（宏观滤网与止损）
					</h2>
					{diffBlocks.has("regime") && (
						<span className="rounded-(--radius-xs) bg-(--brand-accent) px-1.5 py-0.5 text-xs text-(--brand-accent-fg)">
							较父版有改动
						</span>
					)}
				</div>
				<div className="grid gap-2 text-xs sm:grid-cols-2">
					<label className="grid gap-1 text-(--text-secondary)">
						宏观状态滤网
						<select
							disabled={!isDraft}
							value={draft.regime.macro_regime_filter}
							onChange={(e) => {
								const filterVal = e.currentTarget.value as StrategySpecResponse["regime"]["macro_regime_filter"];
								patchDraft((p) => ({ ...p, regime: { ...p.regime, macro_regime_filter: filterVal } }));
							}}
							className={INPUT_CLASS}
						>
							<option value="none">不启用</option>
							<option value="risk_on_only">仅 Risk-On 做多</option>
							<option value="defensive_cash">防御期切现金</option>
						</select>
					</label>
					<label className="grid gap-1 text-(--text-secondary)">
						市场宽度下限（%）
						<input
							disabled={!isDraft}
							type="number"
							placeholder="留空不限"
							value={
								draft.regime.breadth_min_ratio != null ? Number((draft.regime.breadth_min_ratio * 100).toFixed(4)) : ""
							}
							onChange={(e) => {
								const raw = e.currentTarget.value;
								patchDraft((p) => ({
									...p,
									regime: { ...p.regime, breadth_min_ratio: raw === "" ? null : Number(raw) / 100 },
								}));
							}}
							className={INPUT_CLASS}
						/>
					</label>
					<label className="grid gap-1 text-(--text-secondary)">
						追踪止损模式
						<select
							disabled={!isDraft}
							data-testid="strategy-v3-trailing-stop-mode"
							value={draft.regime.trailing_stop_mode ?? "none"}
							onChange={(e) => {
								const mode = e.currentTarget.value as StrategySpecResponse["regime"]["trailing_stop_mode"];
								patchDraft((p) => ({
									...p,
									regime: {
										...p.regime,
										trailing_stop_mode: mode,
										...(mode === "none" ? { trailing_stop_value: null } : {}),
									},
								}));
							}}
							className={INPUT_CLASS}
						>
							<option value="none">无</option>
							<option value="hwm_pct">高水位追踪止损 HWM</option>
							<option value="atr_multiple">ATR 动态止损</option>
						</select>
					</label>
					<label className="grid gap-1 text-(--text-secondary)">
						追踪止损阈值（
						{draft.regime.trailing_stop_mode === "atr_multiple" ? "ATR_20 倍数，如 2.5" : "比例，如 0.1 = 10%"}）
						<input
							disabled={!isDraft || (draft.regime.trailing_stop_mode ?? "none") === "none"}
							data-testid="strategy-v3-trailing-stop-value"
							type="number"
							step={draft.regime.trailing_stop_mode === "atr_multiple" ? "0.1" : "0.01"}
							min={draft.regime.trailing_stop_mode === "atr_multiple" ? "0.1" : "0.01"}
							placeholder={
								draft.regime.trailing_stop_mode === "atr_multiple"
									? "如 2.5×ATR_20"
									: draft.regime.trailing_stop_mode === "hwm_pct"
										? "如 0.10 = 10% 回撤"
										: "启用追踪止损后填写"
							}
							value={draft.regime.trailing_stop_value ?? ""}
							onChange={(e) => {
								const raw = e.currentTarget.value;
								const parsed = Number(raw);
								patchDraft((p) => ({
									...p,
									regime: {
										...p.regime,
										trailing_stop_value: raw === "" || !Number.isFinite(parsed) || parsed <= 0 ? null : parsed,
									},
								}));
							}}
							className={INPUT_CLASS}
						/>
					</label>
					<label className="grid gap-1 text-(--text-secondary)">
						年化目标波动率 (Vol Targeting)
						<input
							disabled={!isDraft}
							data-testid="strategy-v3-target-vol-annual"
							type="number"
							step="0.01"
							min="0.01"
							placeholder="留空不控仓，如 0.15 = 15%"
							value={draft.regime.target_vol_annual ?? ""}
							onChange={(e) => {
								const raw = e.currentTarget.value;
								const parsed = Number(raw);
								patchDraft((p) => ({
									...p,
									regime: {
										...p.regime,
										target_vol_annual: raw === "" || !Number.isFinite(parsed) || parsed <= 0 ? null : parsed,
									},
								}));
							}}
							className={INPUT_CLASS}
						/>
					</label>
					<div className="min-w-48">
						<InstrumentAutocomplete
							label="防御替代资产（国债/短融/黄金 ETF，留空切现金）"
							placeholder="搜索 511010 / 黄金ETF / hjetf"
							disabled={!isDraft}
							options={defensiveInstrumentSearch.options}
							value={
								defensiveAssetId
									? (defensiveInstrumentSearch.options.find((o) => o.instrumentId === defensiveAssetId) ??
										defensiveSelectedOption)
									: null
							}
							isLoading={defensiveInstrumentSearch.isLoading}
							onQueryChange={defensiveInstrumentSearch.setQuery}
							onSelect={(opt) =>
								patchDraft((p) => ({
									...p,
									regime: { ...p.regime, defensive_asset_instrument_id: opt ? opt.instrumentId : null },
								}))
							}
							testId="strategy-v3-defensive-asset-autocomplete"
						/>
					</div>
					<label className="grid gap-1 text-(--text-secondary)">
						移动止损（比例，如 0.1 = 10%）
						<input
							disabled={!isDraft}
							type="number"
							step="0.01"
							placeholder="留空不启"
							value={draft.regime.trailing_stop_rate ?? ""}
							onChange={(e) => {
								const raw = e.currentTarget.value;
								patchDraft((p) => ({
									...p,
									regime: { ...p.regime, trailing_stop_rate: raw === "" ? null : Number(raw) },
								}));
							}}
							className={INPUT_CLASS}
						/>
					</label>
					<div className="flex items-end pb-1">
						<DittoCheckbox
							disabled={!isDraft}
							checked={draft.regime.april_small_cap_empty}
							onCheckedChange={(checked) =>
								patchDraft((p) => ({ ...p, regime: { ...p.regime, april_small_cap_empty: checked } }))
							}
							label="四月财报季小市值空仓规则"
						/>
					</div>
				</div>
			</section>

			<section aria-label="Block 4 权重与 Buffer 缓冲换仓" className={blockClass("allocation")}>
				<div className="flex items-center justify-between">
					<h2 className="text-sm font-semibold text-(--text-primary)">
						4. Allocation &amp; Buffer Rebalance（权重与缓冲换仓）
					</h2>
					{diffBlocks.has("allocation") && (
						<span className="rounded-(--radius-xs) bg-(--brand-accent) px-1.5 py-0.5 text-xs text-(--brand-accent-fg)">
							较父版有改动
						</span>
					)}
				</div>
				<div className="grid gap-2 text-xs sm:grid-cols-3">
					<label className="grid gap-1 text-(--text-secondary)">
						配权算法
						<select
							disabled={!isDraft}
							value={draft.allocation.allocation_method}
							onChange={(e) => {
								const method = e.currentTarget.value as StrategySpecResponse["allocation"]["allocation_method"];
								patchDraft((p) => ({ ...p, allocation: { ...p.allocation, allocation_method: method } }));
							}}
							className={INPUT_CLASS}
						>
							<option value="equal_weight">等权 Equal Weight</option>
							<option value="inverse_vol">波动率倒数 Inverse Vol</option>
							<option value="risk_parity">风险平价 Risk Parity (ERC)</option>
							<option value="score_weight">得分加权</option>
							<option value="cvxpy_turnover_penalized">CVXPY 换手惩罚优化</option>
							<option value="cvxpy_cvar">CVXPY 尾部风险最小化 (CVaR)</option>
							<option value="cvxpy_risk_parity">CVXPY 凸风险平价 (ERC)</option>
						</select>
					</label>
					<label className="grid gap-1 text-(--text-secondary)">
						调仓周期
						<select
							disabled={!isDraft}
							value={draft.allocation.rebalance_freq}
							onChange={(e) => {
								const freq = e.currentTarget.value as StrategySpecResponse["allocation"]["rebalance_freq"];
								patchDraft((p) => ({ ...p, allocation: { ...p.allocation, rebalance_freq: freq } }));
							}}
							className={INPUT_CLASS}
						>
							<option value="daily">日度</option>
							<option value="weekly">周度</option>
							<option value="monthly">月度</option>
						</select>
					</label>
					<label className="grid gap-1 text-(--text-secondary)">
						单票权重上限
						<input
							disabled={!isDraft}
							type="number"
							step="0.05"
							value={draft.allocation.max_single_weight}
							onChange={(e) => {
								const maxW = Number(e.currentTarget.value) || 0.25;
								patchDraft((p) => ({ ...p, allocation: { ...p.allocation, max_single_weight: maxW } }));
							}}
							className={INPUT_CLASS}
						/>
					</label>
					<label className="grid gap-1 text-(--text-secondary)">
						Buffer 买入秩 K₁ (≤K₁ 买)
						<input
							aria-label="Buffer 买入秩 K1"
							disabled={!isDraft}
							type="number"
							min={1}
							value={draft.allocation.enter_rank}
							onChange={(e) => {
								const enterRank = Math.max(1, Number(e.currentTarget.value) || 1);
								patchDraft((p) => ({ ...p, allocation: { ...p.allocation, enter_rank: enterRank } }));
							}}
							className={INPUT_CLASS}
						/>
					</label>
					<label className="grid gap-1 text-(--text-secondary)">
						Buffer 卖出秩 K₂ (&gt;K₂ 卖)
						<input
							aria-label="Buffer 卖出秩 K2"
							disabled={!isDraft}
							type="number"
							min={1}
							value={draft.allocation.exit_rank}
							onChange={(e) => {
								const exitRank = Math.max(1, Number(e.currentTarget.value) || 1);
								patchDraft((p) => ({ ...p, allocation: { ...p.allocation, exit_rank: exitRank } }));
							}}
							className={INPUT_CLASS}
						/>
					</label>
					<label className="grid gap-1 text-(--text-secondary)">
						换手惩罚系数 λ (CVXPY)
						<input
							disabled={!isDraft}
							data-testid="strategy-v3-turnover-penalty-lambda"
							type="number"
							step="0.005"
							min="0"
							placeholder="留空默认，如 0.02"
							value={draft.allocation.turnover_penalty_lambda ?? ""}
							onChange={(e) => {
								const raw = e.currentTarget.value;
								const parsed = Number(raw);
								patchDraft((p) => ({
									...p,
									allocation: {
										...p.allocation,
										turnover_penalty_lambda: raw === "" || !Number.isFinite(parsed) || parsed < 0 ? null : parsed,
									},
								}));
							}}
							className={INPUT_CLASS}
						/>
					</label>
					<label className="grid gap-1 text-(--text-secondary)">
						申万一级行业集中度上限
						<input
							disabled={!isDraft}
							data-testid="strategy-v3-max-industry-weight"
							type="number"
							step="0.01"
							min="0.01"
							max="1"
							placeholder="留空不限，如 0.25 = 25%"
							value={draft.allocation.max_industry_weight ?? ""}
							onChange={(e) => {
								const raw = e.currentTarget.value;
								const parsed = Number(raw);
								patchDraft((p) => ({
									...p,
									allocation: {
										...p.allocation,
										max_industry_weight:
											raw === "" || !Number.isFinite(parsed) || parsed <= 0 || parsed > 1 ? null : parsed,
									},
								}));
							}}
							className={INPUT_CLASS}
						/>
					</label>
					<div className="self-end pb-1.5 text-(--text-secondary)">
						缓冲带 ({draft.allocation.enter_rank}, {draft.allocation.exit_rank}] 持仓保留降换手
					</div>
				</div>
			</section>

			<section aria-label="Block 5 执行假设" className={`${blockClass("execution")} lg:col-span-2`}>
				<div className="flex items-center justify-between">
					<h2 className="text-sm font-semibold text-(--text-primary)">5. Execution Assumptions（执行与冲击假设）</h2>
					{diffBlocks.has("execution") && (
						<span className="rounded-(--radius-xs) bg-(--brand-accent) px-1.5 py-0.5 text-xs text-(--brand-accent-fg)">
							较父版有改动
						</span>
					)}
				</div>
				<div className="grid gap-2 text-xs sm:grid-cols-4 lg:grid-cols-7">
					<label className="grid gap-1 text-(--text-secondary)">
						成交价口径
						<select
							disabled={!isDraft}
							value={draft.execution.price_mode}
							onChange={(e) => {
								const priceMode = e.currentTarget.value as StrategySpecResponse["execution"]["price_mode"];
								patchDraft((p) => ({ ...p, execution: { ...p.execution, price_mode: priceMode } }));
							}}
							className={INPUT_CLASS}
						>
							<option value="next_open">次日开盘价</option>
							<option value="next_vwap">次日成交均价</option>
							<option value="close">当日收盘价</option>
						</select>
					</label>
					{(
						[
							["commission_rate", "佣金费率", "0.0001"],
							["stamp_duty_rate", "印花税率（卖出）", "0.0001"],
							["transfer_fee_rate", "过户费率", "0.00001"],
							["base_slippage_bps", "基础滑点 (bps)", "0.5"],
							["impact_y", "平方根冲击系数 Y", "0.05"],
							["max_adv_participation", "ADV 参与率上限", "0.01"],
						] as const
					).map(([field, label, step]) => (
						<label key={field} className="grid gap-1 text-(--text-secondary)">
							{label}
							<input
								disabled={!isDraft}
								type="number"
								step={step}
								value={draft.execution[field]}
								onChange={(e) => {
									const val = Number(e.currentTarget.value);
									const safeVal = Number.isFinite(val) && val >= 0 ? val : 0;
									patchDraft((p) => ({ ...p, execution: { ...p.execution, [field]: safeVal } }));
								}}
								className={INPUT_CLASS}
							/>
						</label>
					))}
				</div>
			</section>
		</>
	);
}
