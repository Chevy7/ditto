import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import {
	createFalsifiedHypothesis,
	deleteFalsifiedHypothesis,
	listFalsifiedHypotheses,
	researchWorkspaceKeys,
} from "@/entities/query-clock";
import { describeApiError } from "@/lib/api-error-text";

export interface FactorFalsifiedArchiveDrawerProps {
	readonly open: boolean;
	readonly onOpenChange: (open: boolean) => void;
	readonly currentFormula: string;
	readonly currentUniverse: string;
}

/**
 * Persisted Falsified Hypotheses Archive Drawer (SQLite Tier-1 backed, US 19).
 * Prevents re-researching previously falsified factor hypotheses months later.
 */
export function FactorFalsifiedArchiveDrawer({
	open,
	onOpenChange,
	currentFormula,
	currentUniverse,
}: FactorFalsifiedArchiveDrawerProps) {
	const queryClient = useQueryClient();
	const [evidenceSummary, setEvidenceSummary] = useState("");
	const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
	const queryKey = researchWorkspaceKeys.falsifiedHypotheses();

	const listQuery = useQuery({
		queryKey,
		queryFn: ({ signal }) => listFalsifiedHypotheses(signal),
		enabled: open,
	});

	const createMutation = useMutation({
		mutationFn: () =>
			createFalsifiedHypothesis({
				formula: currentFormula,
				universe_scope: currentUniverse || "csi800",
				evidence_summary: evidenceSummary.trim(),
			}),
		onSuccess: () => {
			setEvidenceSummary("");
			void queryClient.invalidateQueries({ queryKey });
		},
	});

	const deleteMutation = useMutation({
		mutationFn: (hypothesisId: string) => deleteFalsifiedHypothesis(hypothesisId),
		onSuccess: () => {
			setConfirmDeleteId(null);
			void queryClient.invalidateQueries({ queryKey });
		},
	});

	const hypotheses = listQuery.data?.hypotheses ?? [];

	return (
		<Sheet open={open} onOpenChange={onOpenChange}>
			<SheetContent
				side="right"
				className="w-full max-w-lg overflow-y-auto"
				data-testid="factor-falsified-archive-panel"
			>
				<SheetHeader>
					<SheetTitle>已证伪假设档案库</SheetTitle>
					<SheetDescription>
						记录已被证伪的因子公式与反例证据（持久化至本地 SQLite 并随 Tier-1 热备）。
					</SheetDescription>
				</SheetHeader>

				<div className="mt-4 space-y-4 text-xs">
					<div className="space-y-2 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-3">
						<div className="font-semibold text-(--text-primary)">归档当前表达式为已证伪</div>
						<div className="truncate font-mono text-(--text-secondary)" title={currentFormula}>
							公式：{currentFormula}
						</div>
						<div className="font-data text-(--text-tertiary)">资产池：{currentUniverse || "csi800"}</div>
						<textarea
							rows={3}
							aria-label="证伪证据摘要"
							data-testid="falsified-evidence-input"
							value={evidenceSummary}
							onChange={(e) => setEvidenceSummary(e.currentTarget.value)}
							placeholder="填写证伪原因：例如剔除最佳 2 月后收益缩水、Q4/Q5 倒挂或急跌月持续失效…"
							className="w-full resize-none rounded-(--radius-2) border border-(--border-default) bg-(--surface-panel-base) p-2 text-xs text-(--text-primary) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
						/>
						<Button
							type="button"
							size="xs"
							data-testid="falsified-archive-submit"
							disabled={!evidenceSummary.trim() || !currentFormula.trim() || createMutation.isPending}
							onClick={() => createMutation.mutate()}
						>
							{createMutation.isPending ? "归档中…" : "确认归档至证伪库"}
						</Button>
						{createMutation.isError && (
							<p role="alert" className="text-xs text-(--status-danger-fg)">
								归档失败：{describeApiError(createMutation.error)}
							</p>
						)}
					</div>

					<div className="space-y-2">
						<h3 className="font-semibold text-(--text-primary)">历史已证伪记录（{hypotheses.length}）</h3>
						{deleteMutation.isError && (
							<p role="alert" className="text-xs text-(--status-danger-fg)">
								删除记录失败：{describeApiError(deleteMutation.error)}
							</p>
						)}
						{listQuery.isLoading ? (
							<p className="text-(--text-tertiary)">正在读取证伪库…</p>
						) : listQuery.isError ? (
							<div
								role="alert"
								className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-3) border border-(--status-danger-fg)/50 bg-(--status-danger-bg) px-2.5 py-2 text-xs text-(--status-danger-fg)"
							>
								<span>读取证伪库失败：{describeApiError(listQuery.error)}</span>
								<Button type="button" size="xs" variant="outline" onClick={() => void listQuery.refetch()}>
									重试
								</Button>
							</div>
						) : hypotheses.length === 0 ? (
							<p className="text-(--text-tertiary)">暂无已证伪假设记录。</p>
						) : (
							<ul className="space-y-2">
								{hypotheses.map((item) => (
									<li
										key={item.hypothesis_id}
										data-testid={`falsified-item-${item.hypothesis_id}`}
										className="space-y-1 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) p-2.5"
									>
										<div className="flex items-start justify-between gap-2">
											<code className="break-all font-mono text-xs text-(--text-primary)">{item.formula}</code>
											{confirmDeleteId === item.hypothesis_id ? (
												<span className="inline-flex shrink-0 items-center gap-1">
													<Button
														type="button"
														size="xs"
														variant="destructive"
														data-testid={`falsified-delete-confirm-${item.hypothesis_id}`}
														disabled={deleteMutation.isPending}
														onClick={() => deleteMutation.mutate(item.hypothesis_id)}
													>
														确认删除
													</Button>
													<Button type="button" size="xs" variant="outline" onClick={() => setConfirmDeleteId(null)}>
														取消
													</Button>
												</span>
											) : (
												<button
													type="button"
													data-testid={`falsified-delete-${item.hypothesis_id}`}
													disabled={deleteMutation.isPending}
													onClick={() => setConfirmDeleteId(item.hypothesis_id)}
													className="shrink-0 text-xs text-(--status-danger-fg) hover:underline"
												>
													删除
												</button>
											)}
										</div>
										<p className="text-(--text-secondary)">{item.evidence_summary}</p>
										<p className="font-data text-xs text-(--text-tertiary)">
											资产池 {item.universe_scope} · 归档日 {item.archived_date}
										</p>
									</li>
								))}
							</ul>
						)}
					</div>
				</div>
			</SheetContent>
		</Sheet>
	);
}
