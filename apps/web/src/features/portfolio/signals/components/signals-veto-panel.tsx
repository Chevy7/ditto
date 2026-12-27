import { Button } from "@/components/ui/button";
import type { VetoPreviewResponse } from "@/entities/account";
import { VETO_REASONS, type VetoDraft } from "../model/signals-view-model";

const INPUT_CLASS =
	"rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2 py-1 font-data text-xs text-(--text-primary) focus-visible:outline-2 focus-visible:outline-(--border-focus)";

export interface SignalsVetoPanelProps {
	readonly vetoDraft: VetoDraft;
	readonly vetoPreviewResult: VetoPreviewResponse | null;
	readonly isHistoricalReadOnly: boolean;
	readonly isSubmitting: boolean;
	readonly onUpdateDraft: (next: VetoDraft) => void;
	readonly onClose: () => void;
	readonly onSubmit: (draft: VetoDraft) => void;
}

/**
 * Hairline PA/ICT/Wyckoff Veto Panel with 3-mode batch/single cash preview.
 */
export function SignalsVetoPanel({
	vetoDraft,
	vetoPreviewResult,
	isHistoricalReadOnly,
	isSubmitting,
	onUpdateDraft,
	onClose,
	onSubmit,
}: SignalsVetoPanelProps) {
	return (
		<section
			aria-label="放弃信号并选择否决理由"
			data-testid="signal-veto-panel"
			className="space-y-3 border-t-2 border-(--status-warn-fg) bg-(--surface-panel-base) p-3.5 text-xs"
		>
			<h2 className="text-sm font-semibold text-(--text-primary)">
				放弃信号并记录否决理由 · {vetoDraft.row.ticker} {vetoDraft.row.name}
			</h2>
			{vetoPreviewResult && (
				<div
					data-testid="signal-veto-preview-box"
					data-veto-mode={vetoPreviewResult.mode}
					className="space-y-1.5 border-y border-(--border-subtle) bg-(--surface-canvas) p-2.5 font-data tabular-nums"
				>
					<div className="flex flex-wrap items-center justify-between gap-2">
						<span className="font-sans font-medium text-(--text-primary)">
							否决影响预览 ·{" "}
							{vetoPreviewResult.mode === "single_view"
								? "单笔视角"
								: vetoPreviewResult.mode === "in_batch"
									? "已入选批量"
									: "未入选批量（不影响当前批量现金）"}
						</span>
						<span className="text-(--text-tertiary)">VaR：未重算 · 压力测试：未重算</span>
					</div>
					<div className="grid gap-2 text-(--text-secondary) sm:grid-cols-3">
						<span>
							批量现金变化 ¥
							{new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(
								vetoPreviewResult.batch_cash_delta,
							)}
						</span>
						<span>
							独立假设现金变化 {vetoPreviewResult.standalone_cash_delta >= 0 ? "+" : "−"}¥
							{new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(
								Math.abs(vetoPreviewResult.standalone_cash_delta),
							)}
						</span>
						<span>
							{vetoPreviewResult.industry_weight_before != null &&
							vetoPreviewResult.industry_weight_after != null &&
							vetoPreviewResult.conflict_count_delta != null ? (
								<>
									{vetoPreviewResult.industry} 占比 {(vetoPreviewResult.industry_weight_before * 100).toFixed(1)}% 至{" "}
									{(vetoPreviewResult.industry_weight_after * 100).toFixed(1)}% · 冲突变化{" "}
									{vetoPreviewResult.conflict_count_delta}
								</>
							) : (
								"持仓估值不全，行业与冲突变化待核"
							)}
						</span>
					</div>
					{!vetoPreviewResult.can_veto && vetoPreviewResult.block_reason && (
						<p role="alert" className="font-sans text-(--status-danger-fg)">
							{vetoPreviewResult.block_reason}
						</p>
					)}
				</div>
			)}
			<div className="grid gap-2 sm:grid-cols-2">
				<label className="grid gap-1 text-(--text-secondary)">
					PA / ICT / 威科夫否决主理由
					<select
						aria-label="否决理由代码"
						value={vetoDraft.reasonCode}
						onChange={(e) => onUpdateDraft({ ...vetoDraft, reasonCode: e.currentTarget.value })}
						className={INPUT_CLASS}
					>
						{VETO_REASONS.map((item) => (
							<option key={item.code} value={item.code}>
								{item.label}
							</option>
						))}
					</select>
				</label>
				<label className="grid gap-1 text-(--text-secondary)">
					复盘备注（事后核算 Veto Alpha）
					<input
						aria-label="否决备注"
						value={vetoDraft.note}
						onChange={(e) => onUpdateDraft({ ...vetoDraft, note: e.currentTarget.value })}
						placeholder="记录盘面形态、量价背离或阻力结构依据…"
						className={INPUT_CLASS}
					/>
				</label>
			</div>
			<div className="flex items-center justify-end gap-2">
				<Button size="sm" variant="secondary" onClick={onClose}>
					取消
				</Button>
				<Button
					size="sm"
					variant="default"
					disabled={isSubmitting || isHistoricalReadOnly || vetoPreviewResult?.can_veto === false}
					onClick={() => onSubmit(vetoDraft)}
					data-testid="signal-veto-submit"
				>
					{isSubmitting ? "保存否决中…" : "确认放弃并记录 Veto"}
				</Button>
			</div>
		</section>
	);
}
