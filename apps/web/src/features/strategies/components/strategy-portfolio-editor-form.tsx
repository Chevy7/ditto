import { Button } from "@/components/ui/button";
import type { StrategySpecResponse } from "../api/strategy";
import type { PortfolioRebalanceSyncMode, PortfolioStatus, PortfolioWeightingMode } from "../api/strategy-portfolios";

const INPUT_CLS =
	"h-8 rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-panel-base) px-2 text-xs text-(--text-primary)";

export interface StrategyPortfolioEditorFormProps {
	readonly formMode: "create" | "edit";
	readonly editingId: string | null;
	readonly formName: string;
	readonly onFormNameChange: (value: string) => void;
	readonly formWeightingMode: PortfolioWeightingMode;
	readonly onFormWeightingModeChange: (value: PortfolioWeightingMode) => void;
	readonly formSyncMode: PortfolioRebalanceSyncMode;
	readonly onFormSyncModeChange: (value: PortfolioRebalanceSyncMode) => void;
	readonly formStatus: PortfolioStatus;
	readonly onFormStatusChange: (value: PortfolioStatus) => void;
	readonly activeStrategies: readonly StrategySpecResponse[];
	readonly selectedMemberIds: readonly string[];
	readonly fixedWeights: Readonly<Record<string, string>>;
	readonly onToggleMember: (strategyId: string) => void;
	readonly onFixedWeightChange: (strategyId: string, value: string) => void;
	readonly onEqualizeWeights: () => void;
	readonly isPending: boolean;
	readonly onCancel: () => void;
	readonly onSubmit: () => void;
}

export function StrategyPortfolioEditorForm({
	formMode,
	editingId,
	formName,
	onFormNameChange,
	formWeightingMode,
	onFormWeightingModeChange,
	formSyncMode,
	onFormSyncModeChange,
	formStatus,
	onFormStatusChange,
	activeStrategies,
	selectedMemberIds,
	fixedWeights,
	onToggleMember,
	onFixedWeightChange,
	onEqualizeWeights,
	isPending,
	onCancel,
	onSubmit,
}: StrategyPortfolioEditorFormProps) {
	return (
		<form
			data-testid="portfolio-editor-form"
			className="space-y-3 border-y-2 border-(--brand-accent) bg-(--surface-canvas) p-3 text-xs"
			onSubmit={(e) => {
				e.preventDefault();
				onSubmit();
			}}
		>
			<div className="flex items-center justify-between">
				<h3 className="text-sm font-semibold text-(--text-primary)">
					{formMode === "edit" ? `编辑策略组合 · ${editingId}` : "新建多策略组合（绑定 2–5 条 Active 策略）"}
				</h3>
				<Button type="button" size="xs" variant="outline" onClick={onCancel}>
					取消
				</Button>
			</div>

			<div className="grid gap-2 sm:grid-cols-3">
				<label className="grid gap-1 text-(--text-secondary)">
					组合名称
					<input
						type="text"
						required
						placeholder="如：核心 ETF + 小市值双轮驱动"
						value={formName}
						onChange={(e) => onFormNameChange(e.currentTarget.value)}
						className={INPUT_CLS}
					/>
				</label>
				<label className="grid gap-1 text-(--text-secondary)">
					策略配权模式
					<select
						value={formWeightingMode}
						onChange={(e) => onFormWeightingModeChange(e.currentTarget.value as PortfolioWeightingMode)}
						className={INPUT_CLS}
					>
						<option value="fixed">固定配权 (Fixed)</option>
						<option value="inverse_vol">反波动率 (Inverse Vol)</option>
						<option value="risk_parity">风险平价 (Risk Parity)</option>
					</select>
				</label>
				<label className="grid gap-1 text-(--text-secondary)">
					调仓协同方式
					<select
						value={formSyncMode}
						onChange={(e) => onFormSyncModeChange(e.currentTarget.value as PortfolioRebalanceSyncMode)}
						className={INPUT_CLS}
					>
						<option value="unified">统一协同调仓</option>
						<option value="independent">各策略独立调仓</option>
					</select>
				</label>
			</div>

			{formMode === "edit" && (
				<label className="grid max-w-xs gap-1 text-(--text-secondary)">
					组合状态
					<select
						value={formStatus}
						onChange={(e) => onFormStatusChange(e.currentTarget.value as PortfolioStatus)}
						className={INPUT_CLS}
					>
						<option value="active">Active（参与盘后轧差）</option>
						<option value="paused">Paused（暂停）</option>
						<option value="archived">Archived（归档）</option>
					</select>
				</label>
			)}

			<div className="space-y-1.5">
				<div className="flex flex-wrap items-center justify-between gap-2">
					<span className="font-medium text-(--text-primary)">
						选择成员策略（已选 {selectedMemberIds.length} / 2–5 条 Active 策略）：
					</span>
					{formWeightingMode === "fixed" && selectedMemberIds.length >= 2 && (
						<Button type="button" size="xs" variant="outline" onClick={onEqualizeWeights}>
							一键等分固定权重
						</Button>
					)}
				</div>
				{activeStrategies.length === 0 ? (
					<p className="text-(--text-secondary)">当前暂无 Active 策略，请先在单策略目录激活至少 2 条策略。</p>
				) : (
					<div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
						{activeStrategies.map((strat) => {
							const picked = selectedMemberIds.includes(strat.strategy_id);
							return (
								<div
									key={strat.strategy_id}
									className={`flex items-center justify-between gap-2 border px-2.5 py-1.5 ${
										picked
											? "border-(--brand-accent) bg-(--surface-panel-base)"
											: "border-(--border-subtle) bg-(--surface-panel-base)"
									}`}
								>
									<button
										type="button"
										aria-pressed={picked}
										data-testid={`portfolio-member-toggle-${strat.strategy_id}`}
										onClick={() => onToggleMember(strat.strategy_id)}
										className="min-w-0 flex-1 text-left focus-visible:outline-2 focus-visible:outline-(--border-focus)"
									>
										<div className="truncate font-medium text-(--text-primary)">
											{picked ? "✓ " : "+ "}
											{strat.name}
										</div>
										<div className="truncate font-data text-(--text-secondary)">
											v{strat.version} · 前 {strat.alpha.top_k} 名 · 进 {strat.allocation.enter_rank} 退{" "}
											{strat.allocation.exit_rank}
										</div>
									</button>
									{picked && formWeightingMode === "fixed" && (
										<input
											type="number"
											step="0.001"
											min="0.001"
											max="1"
											aria-label={`${strat.name} 固定权重`}
											placeholder="0.50"
											value={fixedWeights[strat.strategy_id] ?? ""}
											onChange={(e) => onFixedWeightChange(strat.strategy_id, e.currentTarget.value)}
											className="h-7 w-20 rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-canvas) px-1.5 font-data text-right tabular-nums"
										/>
									)}
								</div>
							);
						})}
					</div>
				)}
			</div>

			<div className="flex items-center gap-2">
				<Button
					type="submit"
					size="sm"
					disabled={isPending || selectedMemberIds.length < 2 || !formName.trim()}
					data-testid="portfolio-form-submit"
				>
					{isPending ? "保存中…" : formMode === "edit" ? "保存组合修改" : "创建策略组合"}
				</Button>
				{selectedMemberIds.length < 2 && <span className="text-(--text-secondary)">至少选择 2 条 Active 策略</span>}
			</div>
		</form>
	);
}
