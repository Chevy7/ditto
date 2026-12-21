import { Button } from "@/components/ui/button";
import { DittoCheckbox } from "@/components/ui/ditto-checkbox";
import type { ScreenerSpecResponse } from "../api/screener";

const INPUT_CLASS =
	"h-7 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2 font-data text-xs text-(--text-primary) focus-visible:outline-2 focus-visible:outline-(--border-focus)";

export interface ScreenerRulesDrawerProps {
	readonly open: boolean;
	readonly onClose: () => void;
	readonly watchedScreeners: readonly ScreenerSpecResponse[];
	readonly screenerId: string;
	readonly screenerName: string;
	readonly onScreenerNameChange: (val: string) => void;
	readonly assetClass: "stock" | "etf";
	readonly onAssetClassChange: (val: "stock" | "etf") => void;
	readonly minListingDays: number;
	readonly onMinListingDaysChange: (val: number) => void;
	readonly excludeSt: boolean;
	readonly onExcludeStChange: (checked: boolean) => void;
	readonly excludeSuspended: boolean;
	readonly onExcludeSuspendedChange: (checked: boolean) => void;
	readonly excludeOneWordLimit: boolean;
	readonly onExcludeOneWordLimitChange: (checked: boolean) => void;
	readonly excludeUnlock30d: boolean;
	readonly onExcludeUnlock30dChange: (checked: boolean) => void;
	readonly excludeReduce30d: boolean;
	readonly onExcludeReduce30dChange: (checked: boolean) => void;
	readonly factorExpression: string;
	readonly onFactorExpressionChange: (val: string) => void;
	readonly topK: number;
	readonly onTopKChange: (val: number) => void;
	readonly factorDirection: "desc" | "asc";
	readonly onFactorDirectionChange: (val: "desc" | "asc") => void;
	readonly ruleOperator: "gte" | "lte";
	readonly onRuleOperatorChange: (val: "gte" | "lte") => void;
	readonly ruleThreshold: string;
	readonly onRuleThresholdChange: (val: string) => void;
	readonly onDeleteWatched: () => void;
}

/**
 * Collapsible V15 Block 1 (Universe & Mask) + Block 2 (Alpha & Rules) Drawer.
 * Collapsed by default on `/markets/screener` so the ranking crossing table header starts at y <= 145px.
 */
export function ScreenerRulesDrawer({
	open,
	onClose,
	watchedScreeners,
	screenerId,
	screenerName,
	onScreenerNameChange,
	assetClass,
	onAssetClassChange,
	minListingDays,
	onMinListingDaysChange,
	excludeSt,
	onExcludeStChange,
	excludeSuspended,
	onExcludeSuspendedChange,
	excludeOneWordLimit,
	onExcludeOneWordLimitChange,
	excludeUnlock30d,
	onExcludeUnlock30dChange,
	excludeReduce30d,
	onExcludeReduce30dChange,
	factorExpression,
	onFactorExpressionChange,
	topK,
	onTopKChange,
	factorDirection,
	onFactorDirectionChange,
	ruleOperator,
	onRuleOperatorChange,
	ruleThreshold,
	onRuleThresholdChange,
	onDeleteWatched,
}: ScreenerRulesDrawerProps) {
	if (!open) return null;

	const isWatched = watchedScreeners.some((s) => s.screener_id === screenerId);

	return (
		<section
			aria-label="Block 1+2 筛选定义"
			data-testid="screener-rules-drawer"
			className="shrink-0 border-b border-(--border-default) bg-(--surface-canvas) px-4 py-3 text-xs"
		>
			<div className="mb-2.5 flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) pb-2">
				<span className="font-semibold text-(--text-primary)">Block 1 资产池排雷 + Block 2 打分规则</span>
				<div className="flex flex-wrap items-center gap-2">
					{isWatched && (
						<Button type="button" size="xs" variant="destructive" onClick={onDeleteWatched}>
							删除当前跟踪
						</Button>
					)}
					<Button type="button" size="xs" variant="outline" onClick={onClose}>
						收起条件
					</Button>
				</div>
			</div>

			<div className="grid gap-4 lg:grid-cols-2">
				<div className="space-y-2">
					<div className="grid gap-2 sm:grid-cols-3">
						<label className="grid gap-1 text-(--text-secondary)">
							筛选器名称
							<input
								aria-label="筛选器名称"
								value={screenerName}
								onChange={(e) => onScreenerNameChange(e.currentTarget.value)}
								className={INPUT_CLASS}
							/>
						</label>
						<label className="grid gap-1 text-(--text-secondary)">
							资产类别
							<select
								aria-label="资产类别"
								value={assetClass}
								onChange={(e) => onAssetClassChange(e.currentTarget.value as "stock" | "etf")}
								className={INPUT_CLASS}
							>
								<option value="stock">A 股</option>
								<option value="etf">ETF</option>
							</select>
						</label>
						<label className="grid gap-1 text-(--text-secondary)">
							最小上市天数
							<input
								aria-label="最小上市天数"
								type="number"
								min={0}
								value={minListingDays}
								onChange={(e) => onMinListingDaysChange(Number(e.currentTarget.value) || 0)}
								className={INPUT_CLASS}
							/>
						</label>
					</div>
					<div className="flex flex-wrap gap-x-4 gap-y-1.5 pt-1">
						<DittoCheckbox checked={excludeSt} onCheckedChange={onExcludeStChange} label="排除 ST/*ST" />
						<DittoCheckbox checked={excludeSuspended} onCheckedChange={onExcludeSuspendedChange} label="排除停牌" />
						<DittoCheckbox
							checked={excludeOneWordLimit}
							onCheckedChange={onExcludeOneWordLimitChange}
							label="排除一字板"
						/>
						<DittoCheckbox
							checked={excludeUnlock30d}
							onCheckedChange={onExcludeUnlock30dChange}
							label="近30日解禁排雷"
						/>
						<DittoCheckbox
							checked={excludeReduce30d}
							onCheckedChange={onExcludeReduce30dChange}
							label="近30日减持排雷"
						/>
					</div>
				</div>

				<div className="space-y-2">
					<div className="grid gap-2 sm:grid-cols-3">
						<label className="grid gap-1 text-(--text-secondary) sm:col-span-2">
							因子打分表达式（DSL）
							<input
								aria-label="因子打分表达式"
								value={factorExpression}
								onChange={(e) => onFactorExpressionChange(e.currentTarget.value)}
								className={INPUT_CLASS}
							/>
						</label>
						<label className="grid gap-1 text-(--text-secondary)">
							Top-K 数量
							<input
								aria-label="Top-K 数量"
								type="number"
								min={1}
								max={500}
								value={topK}
								onChange={(e) => onTopKChange(Math.max(1, Number(e.currentTarget.value) || 20))}
								className={INPUT_CLASS}
							/>
						</label>
					</div>
					<div className="grid gap-2 sm:grid-cols-3">
						<label className="grid gap-1 text-(--text-secondary)">
							排序方向
							<select
								aria-label="排序方向"
								value={factorDirection}
								onChange={(e) => onFactorDirectionChange(e.currentTarget.value as "desc" | "asc")}
								className={INPUT_CLASS}
							>
								<option value="desc">由高到低（降序）</option>
								<option value="asc">由低到高（升序）</option>
							</select>
						</label>
						<label className="grid gap-1 text-(--text-secondary)">
							阈值比较
							<select
								aria-label="阈值比较"
								value={ruleOperator}
								onChange={(e) => onRuleOperatorChange(e.currentTarget.value as "gte" | "lte")}
								className={INPUT_CLASS}
							>
								<option value="gte">得分 ≥ 阈值</option>
								<option value="lte">得分 ≤ 阈值</option>
							</select>
						</label>
						<label className="grid gap-1 text-(--text-secondary)">
							过滤阈值（可选）
							<input
								aria-label="过滤阈值"
								type="number"
								step="0.1"
								placeholder="留空不限"
								value={ruleThreshold}
								onChange={(e) => onRuleThresholdChange(e.currentTarget.value)}
								className={INPUT_CLASS}
							/>
						</label>
					</div>
				</div>
			</div>
		</section>
	);
}
