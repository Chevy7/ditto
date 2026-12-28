import { type DittoDslCompletionOption, DittoDslEditor } from "@/components/code";
import { DittoCheckbox } from "@/components/ui/ditto-checkbox";
import type { StrategySpecResponse } from "../api/strategy";

const INPUT_CLASS =
	"h-8 w-full rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-canvas) px-2 font-data text-xs text-(--text-primary) disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-(--border-focus)";

const STUDIO_DSL_COMPLETIONS: readonly DittoDslCompletionOption[] = [
	{ kind: "operator", insertText: "cs_rank()", label: "cs_rank(x)", detail: "截面百分比排序", meta: "截面算子" },
	{ kind: "operator", insertText: "cs_zscore()", label: "cs_zscore(x)", detail: "截面标准化", meta: "截面算子" },
	{ kind: "operator", insertText: "ts_delay()", label: "ts_delay(x, d)", detail: "时序滞后 d 日", meta: "时序算子" },
	{ kind: "operator", insertText: "ts_mean()", label: "ts_mean(x, d)", detail: "滚动均值", meta: "时序算子" },
	{ kind: "operator", insertText: "ts_std()", label: "ts_std(x, d)", detail: "滚动波动率", meta: "时序算子" },
	{
		kind: "operator",
		insertText: "ts_pct_change()",
		label: "ts_pct_change(x, d)",
		detail: "d 日收益率",
		meta: "时序算子",
	},
	{ kind: "operator", insertText: "ts_slope()", label: "ts_slope(x, d)", detail: "滚动斜率", meta: "时序算子" },
	{ kind: "field", insertText: "eq.close", label: "eq.close", detail: "复权收盘价", meta: "个股日频" },
	{ kind: "field", insertText: "eq.amount", label: "eq.amount", detail: "成交额", meta: "个股日频" },
	{ kind: "field", insertText: "fin.roe_ttm", label: "fin.roe_ttm", detail: "ROE(TTM)", meta: "PIT 财报" },
	{ kind: "field", insertText: "etf.close", label: "etf.close", detail: "ETF 复权收盘", meta: "ETF 日频" },
	{ kind: "field", insertText: "macro.cn_10y", label: "macro.cn_10y", detail: "中国10Y国债收益率", meta: "宏观" },
];

export interface StrategyStudioAlphaBlocksProps {
	readonly draft: StrategySpecResponse;
	readonly isDraft: boolean;
	readonly diffBlocks: ReadonlySet<string>;
	readonly patchDraft: (updater: (prev: StrategySpecResponse) => StrategySpecResponse) => void;
}

export function StrategyStudioAlphaBlocks({ draft, isDraft, diffBlocks, patchDraft }: StrategyStudioAlphaBlocksProps) {
	const blockClass = (blockName: string) =>
		`space-y-2.5 border-t pt-3 ${diffBlocks.has(blockName) ? "border-t-2 border-(--brand-accent)" : "border-(--border-subtle)"}`;

	return (
		<>
			<section aria-label="Block 1 资产池与排雷" className={blockClass("universe")}>
				<div className="flex items-center justify-between">
					<h2 className="text-sm font-semibold text-(--text-primary)">1. Universe &amp; Mask（资产池与排雷）</h2>
					{diffBlocks.has("universe") && (
						<span className="rounded-(--radius-xs) bg-(--brand-accent) px-1.5 py-0.5 text-xs text-(--brand-accent-fg)">
							较父版有改动
						</span>
					)}
				</div>
				<div className="grid gap-2 text-xs sm:grid-cols-3">
					<label className="grid gap-1 text-(--text-secondary)">
						资产类别
						<select
							disabled={!isDraft}
							value={draft.universe.asset_class}
							onChange={(e) => {
								const assetClass = e.currentTarget.value as "stock" | "etf";
								patchDraft((p) => ({ ...p, universe: { ...p.universe, asset_class: assetClass } }));
							}}
							className={INPUT_CLASS}
						>
							<option value="stock">A 股</option>
							<option value="etf">ETF</option>
						</select>
					</label>
					<label className="grid gap-1 text-(--text-secondary)">
						最小上市天数
						<input
							disabled={!isDraft}
							type="number"
							value={draft.universe.min_listing_days}
							onChange={(e) => {
								const days = Number(e.currentTarget.value) || 0;
								patchDraft((p) => ({ ...p, universe: { ...p.universe, min_listing_days: days } }));
							}}
							className={INPUT_CLASS}
						/>
					</label>
					<label className="grid gap-1 text-(--text-secondary)">
						最小 20 日均成交额
						<input
							disabled={!isDraft}
							type="number"
							value={draft.universe.min_adv_20d}
							onChange={(e) => {
								const adv = Number(e.currentTarget.value) || 0;
								patchDraft((p) => ({ ...p, universe: { ...p.universe, min_adv_20d: adv } }));
							}}
							className={INPUT_CLASS}
						/>
					</label>
				</div>
				<div className="flex flex-wrap gap-x-4 gap-y-2 text-xs">
					{(
						[
							["exclude_st", "排除 ST"],
							["exclude_suspended", "排除停牌"],
							["exclude_one_word_limit", "排除一字板"],
							["exclude_recent_unlock_30d", "30日解禁排雷"],
							["exclude_recent_holder_reduce_30d", "30日减持排雷"],
							["exclude_recent_earnings_loss_30d", "30日预亏排雷"],
						] as const
					).map(([key, label]) => (
						<DittoCheckbox
							key={key}
							disabled={!isDraft}
							checked={draft.universe[key]}
							onCheckedChange={(checked) => patchDraft((p) => ({ ...p, universe: { ...p.universe, [key]: checked } }))}
							label={label}
						/>
					))}
				</div>
			</section>

			<section aria-label="Block 2 打分与排序" className={blockClass("alpha")}>
				<div className="flex items-center justify-between">
					<h2 className="text-sm font-semibold text-(--text-primary)">2. Alpha / Ranking（多因子打分与中性化）</h2>
					{diffBlocks.has("alpha") && (
						<span className="rounded-(--radius-xs) bg-(--brand-accent) px-1.5 py-0.5 text-xs text-(--brand-accent-fg)">
							较父版有改动
						</span>
					)}
				</div>
				<div className="grid gap-2 text-xs">
					<div className="grid gap-1 text-(--text-secondary)">
						<span>复合打分公式（DSL）</span>
						<DittoDslEditor
							id="strategy-v3-alpha-dsl"
							testId="strategy-v3-alpha-codemirror"
							ariaLabel="复合打分公式（DSL）"
							disabled={!isDraft}
							value={draft.alpha.composite_expression}
							completions={STUDIO_DSL_COMPLETIONS}
							minHeightPx={68}
							placeholderText="示例：cs_zscore(ts_pct_change(eq.close, 20)) + cs_rank(fin.roe_ttm)"
							onChange={(expr) => {
								// CodeMirror also reports a programmatic replacement on refetch.
								if (!isDraft || expr === draft.alpha.composite_expression) return;
								patchDraft((p) => ({
									...p,
									alpha: {
										...p.alpha,
										composite_expression: expr,
										factors:
											p.alpha.factors.length === 1
												? p.alpha.factors.map((f) => ({ ...f, expression: expr }))
												: p.alpha.factors,
									},
								}));
							}}
						/>
					</div>
					<div className="grid gap-2 sm:grid-cols-3">
						<label className="grid gap-1 text-(--text-secondary)">
							合成方式
							<select
								disabled={!isDraft}
								value={draft.alpha.combine_method}
								onChange={(e) => {
									const method = e.currentTarget.value as StrategySpecResponse["alpha"]["combine_method"];
									patchDraft((p) => ({ ...p, alpha: { ...p.alpha, combine_method: method } }));
								}}
								className={INPUT_CLASS}
							>
								<option value="equal_weight">等权</option>
								<option value="ic_weighted">IC 加权</option>
								<option value="ic_ir_weighted">ICIR 加权</option>
							</select>
						</label>
						<label className="grid gap-1 text-(--text-secondary)">
							标准化
							<select
								disabled={!isDraft}
								value={draft.alpha.standardize}
								onChange={(e) => {
									const standardize = e.currentTarget.value as StrategySpecResponse["alpha"]["standardize"];
									patchDraft((p) => ({ ...p, alpha: { ...p.alpha, standardize } }));
								}}
								className={INPUT_CLASS}
							>
								<option value="zscore">Z-Score</option>
								<option value="rank">Rank 秩</option>
								<option value="none">不处理</option>
							</select>
						</label>
						<label className="grid gap-1 text-(--text-secondary)">
							Top-K 候选
							<input
								disabled={!isDraft}
								type="number"
								min={1}
								value={draft.alpha.top_k}
								onChange={(e) => {
									const topK = Math.max(1, Number(e.currentTarget.value) || 1);
									patchDraft((p) => ({ ...p, alpha: { ...p.alpha, top_k: topK } }));
								}}
								className={INPUT_CLASS}
							/>
						</label>
					</div>
					<div className="flex flex-wrap gap-4">
						<DittoCheckbox
							disabled={!isDraft}
							checked={draft.alpha.neutralize_industry}
							onCheckedChange={(checked) =>
								patchDraft((p) => ({ ...p, alpha: { ...p.alpha, neutralize_industry: checked } }))
							}
							label="申万行业中性化"
						/>
						<DittoCheckbox
							disabled={!isDraft}
							checked={draft.alpha.neutralize_size}
							onCheckedChange={(checked) =>
								patchDraft((p) => ({ ...p, alpha: { ...p.alpha, neutralize_size: checked } }))
							}
							label="市值中性化"
						/>
					</div>
				</div>
			</section>
		</>
	);
}
