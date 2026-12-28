import { Button } from "@/components/ui/button";
import type { PortfolioRebalanceSyncMode, PortfolioStatus, PortfolioWeightingMode } from "../api/strategy-portfolios";
import type { portfolioMemberOptions } from "../model/strategy-identity";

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
	readonly directory:
		| { readonly state: "loading" }
		| { readonly state: "failed"; readonly requestId: string | null; readonly retry: () => void }
		| { readonly state: "ready"; readonly strategies: ReturnType<typeof portfolioMemberOptions> };
	readonly selectedMemberIds: readonly string[];
	readonly inactive: ReadonlyMap<string, number | null>;
	readonly enabledCount: number;
	readonly fixedWeights: Readonly<Record<string, string>>;
	readonly onToggleMember: (strategyId: string) => void;
	readonly onFixedWeightChange: (strategyId: string, value: string) => void;
	readonly onEqualizeWeights: () => void;
	readonly isPending: boolean;
	readonly bindingPending: boolean;
	readonly weightsReady: boolean;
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
	directory,
	selectedMemberIds,
	inactive,
	enabledCount,
	fixedWeights,
	onToggleMember,
	onFixedWeightChange,
	onEqualizeWeights,
	isPending,
	bindingPending,
	weightsReady,
	onCancel,
	onSubmit,
}: StrategyPortfolioEditorFormProps) {
	const unlisted =
		directory.state === "ready"
			? selectedMemberIds.filter((id) => !directory.strategies.some((row) => row.strategyId === id))
			: [];
	const unavailable = unlisted.some((id) => !inactive.has(id));
	const canSave =
		directory.state === "ready" &&
		(formStatus !== "active" || !unavailable) &&
		weightsReady &&
		!bindingPending &&
		!isPending &&
		enabledCount >= 2 &&
		!!formName.trim();
	return (
		<form
			data-testid="portfolio-editor-form"
			className="space-y-3 border-y-2 border-(--brand-accent) bg-(--surface-canvas) p-3 text-xs"
			onSubmit={(e) => {
				e.preventDefault();
				if (canSave) onSubmit();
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
						选择成员策略（已选 {selectedMemberIds.length} 条，启用 {enabledCount} 条，需 2–5 条启用策略）：
					</span>
					{directory.state === "ready" && !unavailable && formWeightingMode === "fixed" && enabledCount >= 2 && (
						<Button type="button" size="xs" variant="outline" onClick={onEqualizeWeights}>
							一键等分固定权重
						</Button>
					)}
				</div>
				{unlisted.map((id) => (
					<p key={id} className="text-(--status-warn-fg)">
						{id} 未列入激活目录
						{inactive.has(id)
							? " · 已停用"
							: (fixedWeights[id] ? " · 权重 " + fixedWeights[id] : "") + "，启用前请移除或先激活。"}
						<Button type="button" size="xs" variant="outline" onClick={() => onToggleMember(id)}>
							移除 {id}
						</Button>
					</p>
				))}
				{directory.state === "loading" ? (
					<p role="status">正在核对组合成员…</p>
				) : directory.state === "failed" ? (
					<p role="alert">
						暂时无法核对组合成员，已保留选择。
						{directory.requestId && <span className="select-all">请求 ID {directory.requestId}</span>}
						<Button type="button" size="xs" variant="outline" onClick={directory.retry}>
							重试成员目录
						</Button>
					</p>
				) : directory.strategies.length === 0 ? (
					<p className="text-(--text-secondary)">当前暂无 Active 策略，请先在单策略目录激活至少 2 条策略。</p>
				) : (
					<div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
						{directory.strategies.map((strat) => {
							const picked = selectedMemberIds.includes(strat.strategyId);
							return (
								<div
									key={strat.strategyId}
									className={`flex items-center justify-between gap-2 border px-2.5 py-1.5 ${
										picked
											? "border-(--brand-accent) bg-(--surface-panel-base)"
											: "border-(--border-subtle) bg-(--surface-panel-base)"
									}`}
								>
									<button
										type="button"
										aria-pressed={picked}
										data-testid={`portfolio-member-toggle-${strat.strategyId}`}
										onClick={() => onToggleMember(strat.strategyId)}
										className="min-w-0 flex-1 text-left focus-visible:outline-2 focus-visible:outline-(--border-focus)"
									>
										<div className="truncate font-medium text-(--text-primary)">
											{picked ? "✓ " : "+ "}
											{strat.name}
											{inactive.has(strat.strategyId) && " · 已停用"}
										</div>
										<div className="truncate font-data text-(--text-secondary)">
											v{strat.version} · 前 {strat.topK} 名 · 进 {strat.enterRank} 退 {strat.exitRank}
										</div>
									</button>
									{picked && !inactive.has(strat.strategyId) && formWeightingMode === "fixed" && (
										<input
											type="number"
											step="any"
											min="0"
											max="1"
											aria-label={`${strat.name} 固定权重`}
											placeholder="0.50"
											value={fixedWeights[strat.strategyId] ?? ""}
											onChange={(e) => onFixedWeightChange(strat.strategyId, e.currentTarget.value)}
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
				<Button type="submit" size="sm" disabled={!canSave} data-testid="portfolio-form-submit">
					{isPending ? "保存中…" : formMode === "edit" ? "保存组合修改" : "创建策略组合"}
				</Button>
				{!weightsReady && (
					<span className="text-(--status-warn-fg)">
						每个启用成员都需填写大于 0 且不超过 1 的固定权重。无法编辑的成员可移除或先恢复原配权模式。
					</span>
				)}
				{enabledCount < 2 && <span className="text-(--text-secondary)">至少选择 2 条 Active 策略</span>}
			</div>
		</form>
	);
}
