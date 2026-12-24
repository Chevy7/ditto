import { Dialog as BaseDialog } from "@base-ui/react/dialog";
import type { RefObject } from "react";
import { Button } from "@/components/ui/button";
import { DittoCheckbox } from "@/components/ui/ditto-checkbox";
import type { ScreenerChangeSourceResponse } from "../api/screener";
import type { ScreenerManualAccountOption } from "../model/screener-view-types";

const INPUT_CLASS =
	"rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2.5 py-1.5 font-data text-sm text-(--color-foreground) focus-visible:outline-2 focus-visible:outline-(--border-focus)";

export interface PlanDraftModalState {
	readonly instrumentId: number;
	readonly tsCode: string;
	readonly name: string;
	readonly allSources: readonly ScreenerChangeSourceResponse[];
	readonly checkedScreenerIds: readonly string[];
	readonly accountId: string;
	readonly nextDayPlanText: string;
	readonly structuredCondition: string | null;
	readonly savedScrollTop: number;
}

function buildStructuredRuleText(sources: readonly ScreenerChangeSourceResponse[]): string {
	return sources
		.map((src) => {
			const dir = src.change_kind === "added" ? "新增" : "退出";
			const metric = src.metric_label || "score";
			const thr = src.threshold !== null ? `阈值 ${src.threshold}` : "TopK 入选";
			return `${src.screener_name}(${dir}): ${metric} ${thr}`;
		})
		.join("；");
}

export interface ScreenerNextDayPlanModalProps {
	readonly planModal: PlanDraftModalState | null;
	readonly observationDate: string;
	readonly manualAccounts: readonly ScreenerManualAccountOption[];
	readonly isHistoricalReadOnly: boolean;
	readonly isSaving: boolean;
	readonly finalFocusRef: RefObject<HTMLElement | null>;
	readonly onChangeModal: (next: PlanDraftModalState) => void;
	readonly onClose: (savedScrollTop: number) => void;
	readonly onSubmit: (modal: PlanDraftModalState) => void;
}

export function ScreenerNextDayPlanModal({
	planModal,
	observationDate,
	manualAccounts,
	isHistoricalReadOnly,
	isSaving,
	finalFocusRef,
	onChangeModal,
	onClose,
	onSubmit,
}: ScreenerNextDayPlanModalProps) {
	return (
		<BaseDialog.Root
			open={planModal !== null}
			onOpenChange={(open) => {
				if (!open && planModal) {
					onClose(planModal.savedScrollTop);
				}
			}}
		>
			{planModal && (
				<BaseDialog.Portal>
					<BaseDialog.Backdrop className="fixed inset-0 z-50 bg-(--surface-overlay)/80" />
					<BaseDialog.Popup
						aria-label="记入次日计划"
						data-testid="screener-next-day-plan-modal"
						finalFocus={finalFocusRef}
						className="fixed top-[50%] left-[50%] z-50 w-full max-w-lg -translate-x-1/2 -translate-y-1/2 rounded-(--radius-md) border border-(--color-border-primary) bg-(--color-surface-2) p-(--density-panel-padding) shadow-lg focus:outline-none"
					>
						<div className="flex items-center justify-between border-b border-(--color-border-subtle) pb-2">
							<BaseDialog.Title className="text-sm font-semibold text-(--color-foreground)">
								记入次日计划 · {planModal.tsCode} {planModal.name}
							</BaseDialog.Title>
							<span className="font-data text-xs text-(--color-foreground-secondary)">观察日 {observationDate}</span>
						</div>

						<div className="mt-3 space-y-3 text-xs">
							<fieldset className="space-y-1.5">
								<legend className="font-medium text-(--color-foreground)">
									引用的筛选依据（默认仅勾选当前展开项）
								</legend>
								{planModal.allSources.map((src) => {
									const checked = planModal.checkedScreenerIds.includes(src.screener_id);
									return (
										<div
											key={src.screener_id}
											className="flex items-center justify-between gap-2 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) px-2.5 py-1.5"
										>
											<span className="flex items-center gap-2 text-(--color-foreground)">
												<DittoCheckbox
													ariaLabel={`${src.screener_name} · ${src.change_kind === "added" ? "新增" : "退出"}`}
													checked={checked}
													onCheckedChange={(isChecked) => {
														const next = isChecked
															? [...planModal.checkedScreenerIds, src.screener_id]
															: planModal.checkedScreenerIds.filter((id) => id !== src.screener_id);
														onChangeModal({ ...planModal, checkedScreenerIds: next });
													}}
												/>
												{src.screener_name} · {src.change_kind === "added" ? "新增" : "退出"}
											</span>
											<span className="font-data text-(--color-foreground-secondary)">较 {src.comparison_date}</span>
										</div>
									);
								})}
							</fieldset>

							<label className="grid gap-1 text-(--color-foreground-secondary)">
								账户归属（默认留空 = 纯观察计划，不自动归入 Paper/首页账户）
								<select
									aria-label="次日计划账户归属"
									value={planModal.accountId}
									onChange={(e) => onChangeModal({ ...planModal, accountId: e.currentTarget.value })}
									className={INPUT_CLASS}
								>
									<option value="">纯观察计划（不绑定账户）</option>
									{manualAccounts.map((acc) => (
										<option key={acc.accountId} value={acc.accountId}>
											Manual · {acc.accountName} ({acc.accountId})
										</option>
									))}
								</select>
							</label>

							<div className="space-y-1.5">
								<div className="flex items-center justify-between">
									<label htmlFor="screener-plan-verify-text" className="text-(--color-foreground-secondary)">
										明天要验证什么（手写自由文本，绝不自动解析为机器规则）
									</label>
									<button
										type="button"
										data-testid="screener-adopt-filter-rule"
										onClick={() => {
											const checkedSources = planModal.allSources.filter((src) =>
												planModal.checkedScreenerIds.includes(src.screener_id),
											);
											const ruleText = buildStructuredRuleText(
												checkedSources.length > 0 ? checkedSources : planModal.allSources,
											);
											onChangeModal({ ...planModal, structuredCondition: ruleText });
										}}
										className="text-(--color-accent) underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-(--border-focus)"
									>
										沿用筛选条件
									</button>
								</div>
								<textarea
									id="screener-plan-verify-text"
									rows={3}
									placeholder="留空或手写明天开盘/盘后需要人工验证的价格结构与量价观察…"
									value={planModal.nextDayPlanText}
									onChange={(e) => onChangeModal({ ...planModal, nextDayPlanText: e.currentTarget.value })}
									className={`${INPUT_CLASS} w-full`}
								/>
								{planModal.structuredCondition && (
									<div
										data-testid="screener-structured-condition"
										className="flex items-center justify-between gap-2 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-2.5 py-1.5 text-(--color-foreground)"
									>
										<span>已绑定结构化条件：{planModal.structuredCondition}</span>
										<button
											type="button"
											onClick={() => onChangeModal({ ...planModal, structuredCondition: null })}
											className="text-(--color-foreground-secondary) underline"
										>
											清除
										</button>
									</div>
								)}
							</div>
						</div>

						<div className="mt-4 flex items-center justify-end gap-2">
							<Button variant="secondary" size="sm" onClick={() => onClose(planModal.savedScrollTop)}>
								取消
							</Button>
							<Button
								variant="default"
								size="sm"
								disabled={isHistoricalReadOnly || isSaving || planModal.checkedScreenerIds.length === 0}
								onClick={() => onSubmit(planModal)}
								data-testid="screener-save-plan-submit"
							>
								{isSaving ? "保存中…" : "保存并返回原行"}
							</Button>
						</div>
					</BaseDialog.Popup>
				</BaseDialog.Portal>
			)}
		</BaseDialog.Root>
	);
}
