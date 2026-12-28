import { useIsMutating, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { diagnosticRequestId, isRejectedWrite } from "@/api/errors";
import { Button } from "@/components/ui/button";
import { paperBindingWrite, paperTargetWrite } from "@/entities/account";
import { useQueryClockStore } from "@/features/shell";
import { describeApiError } from "@/lib/api-error-text";
import {
	createStrategyPortfolio,
	deleteStrategyPortfolio,
	generateStrategyPortfolioNettedSignals,
	type JointCashSimulationResponse,
	type PortfolioMemberRequest,
	type PortfolioRebalanceSyncMode,
	type PortfolioStatus,
	type PortfolioWeightingMode,
	type StrategyPortfolioNettedSignalsResponse,
	type StrategyPortfolioResponse,
	simulateStrategyPortfolioJointCash,
	strategyPortfolioKeys,
	updateStrategyPortfolio,
} from "../api/strategy-portfolios";
import {
	portfolioMembersQueryOptions,
	strategyPortfolioAnalyticsQueryOptions,
	strategyPortfoliosListQueryOptions,
} from "../queries/strategy-queries";
import { StrategyPortfolioAnalyticsSection, WEIGHTING_LABELS } from "./strategy-portfolio-analytics-section";
import { StrategyPortfolioEditorForm } from "./strategy-portfolio-editor-form";
import { StrategyPortfolioNettingSection } from "./strategy-portfolio-netting-section";

function portfolioWriteError(action: "保存" | "删除", err: unknown) {
	if (isRejectedWrite(err)) return action + "组合失败：" + describeApiError(err);
	const id = diagnosticRequestId(err);
	return action + "组合结果待核对，请刷新目录确认后再操作。" + (id ? " 请求 ID " + id : "");
}

function portfolioMembers(
	ids: readonly string[],
	mode: PortfolioWeightingMode,
	weights: Readonly<Record<string, string>>,
	disabled: ReadonlyMap<string, number | null>,
): PortfolioMemberRequest[] | null {
	const rows: PortfolioMemberRequest[] = [];
	for (const id of ids) {
		if (disabled.has(id)) {
			rows.push({ strategy_id: id, fixed_weight: disabled.get(id) ?? null, enabled: false });
			continue;
		}
		const weight = mode === "fixed" ? Number(weights[id]) : null;
		if (weight !== null && (!Number.isFinite(weight) || weight <= 0 || weight > 1)) return null;
		rows.push({ strategy_id: id, fixed_weight: weight, enabled: true });
	}
	return rows;
}

const SYNC_LABELS: Readonly<Record<PortfolioRebalanceSyncMode, string>> = {
	unified: "统一协同调仓",
	independent: "各策略独立调仓",
};

export function StrategyPortfolioWorkspace() {
	const queryClient = useQueryClient();
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const effectiveAsOf = clockMode === "historical" ? clockAsOfDate : null;

	const portfoliosQuery = useQuery(strategyPortfoliosListQueryOptions());
	const activeStrategiesQuery = useQuery(portfolioMembersQueryOptions());

	const portfolios = portfoliosQuery.data ?? [];
	const directory =
		activeStrategiesQuery.isFetching || activeStrategiesQuery.isPending
			? { state: "loading" as const }
			: activeStrategiesQuery.isError
				? {
						state: "failed" as const,
						requestId: diagnosticRequestId(activeStrategiesQuery.error),
						retry: () => void activeStrategiesQuery.refetch(),
					}
				: { state: "ready" as const, strategies: activeStrategiesQuery.data };

	const [selectedPortfolioId, setSelectedPortfolioId] = useState<string | null>(null);
	const resolvedPortfolio = portfolios.find((p) => p.portfolio_id === selectedPortfolioId) ?? portfolios[0] ?? null;

	const [formMode, setFormMode] = useState<"closed" | "create" | "edit">("closed");
	const [editingId, setEditingId] = useState<string | null>(null);
	const [formName, setFormName] = useState("");
	const [formWeightingMode, setFormWeightingMode] = useState<PortfolioWeightingMode>("inverse_vol");
	const [formSyncMode, setFormSyncMode] = useState<PortfolioRebalanceSyncMode>("unified");
	const [formStatus, setFormStatus] = useState<PortfolioStatus>("active");
	const [selectedMemberIds, setSelectedMemberIds] = useState<readonly string[]>([]);
	const [inactive, setInactive] = useState<ReadonlyMap<string, number | null>>(new Map());
	const [fixedWeights, setFixedWeights] = useState<Readonly<Record<string, string>>>({});
	const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
	const [feedback, setFeedback] = useState<{ readonly kind: "ok" | "error"; readonly text: string } | null>(null);

	const [lookbackDays, setLookbackDays] = useState(60);
	const [rollingWindow, setRollingWindow] = useState(20);

	const [capitalCny, setCapitalCny] = useState("1000000");
	const [signalDate, setSignalDate] = useState("");
	const [persistNetted, setPersistNetted] = useState(true);
	const [nettedResult, setNettedResult] = useState<StrategyPortfolioNettedSignalsResponse | null>(null);

	const [jointStartDate, setJointStartDate] = useState("2025-01-02");
	const [jointEndDate, setJointEndDate] = useState("2026-10-15");
	const [jointEnableGc001, setJointEnableGc001] = useState(true);
	const [jointHedgeProduct, setJointHedgeProduct] = useState<"" | "IF" | "IC" | "IM" | "IH">("");
	const [jointResult, setJointResult] = useState<JointCashSimulationResponse | null>(null);

	const analyticsQuery = useQuery(
		strategyPortfolioAnalyticsQueryOptions(
			resolvedPortfolio?.portfolio_id ?? "",
			effectiveAsOf,
			lookbackDays,
			rollingWindow,
		),
	);

	const openCreateForm = () => {
		setFormMode("create");
		setEditingId(null);
		setFormName("");
		setFormWeightingMode("inverse_vol");
		setFormSyncMode("unified");
		setFormStatus("active");
		setSelectedMemberIds([]);
		setInactive(new Map());
		setFixedWeights({});
		setFeedback(null);
	};

	const openEditForm = (portfolio: StrategyPortfolioResponse) => {
		setFormMode("edit");
		setEditingId(portfolio.portfolio_id);
		setFormName(portfolio.name);
		setFormWeightingMode(portfolio.weighting_mode);
		setFormSyncMode(portfolio.rebalance_sync_mode);
		setFormStatus(portfolio.status);
		setSelectedMemberIds(portfolio.members.map((m) => m.strategy_id));
		setInactive(new Map(portfolio.members.filter((m) => !m.enabled).map((m) => [m.strategy_id, m.fixed_weight])));
		setFixedWeights(
			Object.fromEntries(
				portfolio.members.map((m) => [m.strategy_id, m.fixed_weight !== null ? String(m.fixed_weight) : ""]),
			),
		);
		setFeedback(null);
	};

	const toggleMember = (strategyId: string) => {
		setSelectedMemberIds((prev) => {
			if (prev.includes(strategyId)) return prev.filter((id) => id !== strategyId);
			if (prev.length >= 5) return prev;
			return [...prev, strategyId];
		});
	};

	const enabledIds = selectedMemberIds.filter((id) => !inactive.has(id));
	const members = portfolioMembers(selectedMemberIds, formWeightingMode, fixedWeights, inactive);

	const bindingPending = useIsMutating(paperBindingWrite) > 0;
	const refreshTargets = () => queryClient.resetQueries({ queryKey: strategyPortfolioKeys.all });
	const saveMutation = useMutation({
		...paperTargetWrite,
		onSettled: refreshTargets,
		mutationFn: async () => {
			const trimmedName = formName.trim();
			if (!trimmedName) throw new Error("请输入策略组合名称");
			if (enabledIds.length < 2 || selectedMemberIds.length > 5) {
				throw new Error("请绑定 2–5 条 Active 策略组成多策略组合");
			}
			if (!members) throw new Error("请为每个成员填写有效固定权重");
			if (formMode === "edit" && editingId) {
				return updateStrategyPortfolio(editingId, {
					name: trimmedName,
					weighting_mode: formWeightingMode,
					rebalance_sync_mode: formSyncMode,
					status: formStatus,
					members,
				});
			}
			return createStrategyPortfolio({
				name: trimmedName,
				weighting_mode: formWeightingMode,
				rebalance_sync_mode: formSyncMode,
				members,
			});
		},
		onSuccess: (saved) => {
			setFormMode("closed");
			setEditingId(null);
			setSelectedPortfolioId(saved.portfolio_id);
			setFeedback({ kind: "ok", text: `已保存策略组合「${saved.name}」（${saved.members.length} 条策略）。` });
		},
		onError: (err) => setFeedback({ kind: "error", text: portfolioWriteError("保存", err) }),
	});

	const deleteMutation = useMutation({
		...paperTargetWrite,
		onSettled: refreshTargets,
		mutationFn: (portfolioId: string) => deleteStrategyPortfolio(portfolioId),
		onSuccess: (receipt) => {
			setConfirmDeleteId(null);
			if (selectedPortfolioId === receipt.deleted_id) {
				setSelectedPortfolioId(null);
				setNettedResult(null);
			}
			setFeedback({ kind: "ok", text: `已删除策略组合 ${receipt.deleted_id}。` });
		},
		onError: (err) => {
			setConfirmDeleteId(null);
			setFeedback({ kind: "error", text: portfolioWriteError("删除", err) });
		},
	});

	const jointSimMutation = useMutation({
		mutationFn: async () => {
			if (!resolvedPortfolio) throw new Error("请先选择一个策略组合");
			const parsedCap = Number(capitalCny);
			const validCap = Number.isFinite(parsedCap) && parsedCap > 0 ? parsedCap : 1_000_000;
			return simulateStrategyPortfolioJointCash(resolvedPortfolio.portfolio_id, {
				start_date: jointStartDate,
				end_date: jointEndDate,
				as_of_date: effectiveAsOf ?? jointEndDate,
				initial_cash_cny: validCap,
				commission_rate: 0.00025,
				slippage_bps: 5.0,
				enable_gc001: jointEnableGc001,
				gc001_default_annual_rate: 0.018,
				hedge_product: jointHedgeProduct || null,
				target_beta: 0.0,
			});
		},
		onSuccess: (res) => {
			setJointResult(res);
			setFeedback({
				kind: "ok",
				text: `联合资金池 Track 2 轧差仿真完成：轧差效率 ${(res.netting_efficiency_ratio * 100).toFixed(1)}%，真实省费 ¥${res.realized_netting_savings_cny.toLocaleString("en-US", { maximumFractionDigits: 2 })}（+${res.netting_alpha_bps.toFixed(1)} bps）。`,
			});
		},
		onError: (err) => setFeedback({ kind: "error", text: `联合资金池仿真失败：${describeApiError(err)}` }),
	});

	const nettedSignalsMutation = useMutation({
		mutationFn: async () => {
			if (!resolvedPortfolio) throw new Error("请先选择一个策略组合");
			const parsedCap = Number(capitalCny);
			const validCap = Number.isFinite(parsedCap) && parsedCap > 0 ? parsedCap : 1_000_000;
			return generateStrategyPortfolioNettedSignals(resolvedPortfolio.portfolio_id, {
				signalDate: signalDate.trim() || effectiveAsOf || null,
				totalCapitalCny: validCap,
				persist: persistNetted,
			});
		},
		onSuccess: (res) => {
			setNettedResult(res);
			setFeedback({
				kind: "ok",
				text: `Wave 2 净额轧差信号包 ${res.package_id} 已生成：轧差效率 ${(res.netting_efficiency_ratio * 100).toFixed(1)}%，对冲省下成交额 ¥${res.netting_saved_cny.toLocaleString("en-US")}（估算省下费税 ¥${res.netting_saved_cost_cny.toLocaleString("en-US", { maximumFractionDigits: 2 })}）。`,
			});
		},
		onError: (err) => setFeedback({ kind: "error", text: `生成净额轧差信号失败：${describeApiError(err)}` }),
	});

	return (
		<div data-testid="strategy-portfolio-workspace" className="space-y-4">
			<section className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) pb-3 text-xs">
				<div>
					<h2 className="text-sm font-semibold text-(--text-primary)">
						多策略组合 (StrategyPortfolio) · 配权、相关性与 Wave 2 净额轧差
					</h2>
					<p className="mt-0.5 text-(--text-secondary)">
						绑定 2–5 条 Active 策略统一分配资金权重；盘后执行跨策略持仓净额轧差，消除同标的买卖双边磨损。
					</p>
				</div>
				<Button type="button" size="sm" data-testid="portfolio-create-open" onClick={openCreateForm}>
					+ 新建策略组合
				</Button>
			</section>

			{feedback && (
				<div
					role={feedback.kind === "error" ? "alert" : "status"}
					data-testid="portfolio-workspace-feedback"
					className={`border-l-2 pl-3 py-1.5 text-xs ${
						feedback.kind === "error"
							? "border-(--status-danger-fg) text-(--status-danger-fg)"
							: "border-(--brand-accent) text-(--text-primary)"
					}`}
				>
					{feedback.text}
				</div>
			)}

			{formMode !== "closed" && (
				<StrategyPortfolioEditorForm
					formMode={formMode}
					editingId={editingId}
					formName={formName}
					onFormNameChange={setFormName}
					formWeightingMode={formWeightingMode}
					onFormWeightingModeChange={setFormWeightingMode}
					formSyncMode={formSyncMode}
					onFormSyncModeChange={setFormSyncMode}
					formStatus={formStatus}
					onFormStatusChange={setFormStatus}
					directory={directory}
					selectedMemberIds={selectedMemberIds}
					inactive={inactive}
					enabledCount={enabledIds.length}
					fixedWeights={fixedWeights}
					onToggleMember={toggleMember}
					onFixedWeightChange={(sid, val) => setFixedWeights((prev) => ({ ...prev, [sid]: val }))}
					onEqualizeWeights={() => {
						const eq = (1 / enabledIds.length).toFixed(6);
						setFixedWeights(Object.fromEntries(enabledIds.map((id) => [id, eq])));
					}}
					isPending={saveMutation.isPending}
					bindingPending={bindingPending}
					weightsReady={members !== null}
					onCancel={() => setFormMode("closed")}
					onSubmit={() => saveMutation.mutate()}
				/>
			)}

			{portfoliosQuery.isLoading ? (
				<p className="py-4 text-center text-xs text-(--text-secondary)">正在读取多策略组合目录…</p>
			) : portfoliosQuery.isError ? (
				<p role="alert" className="border-l-2 border-(--status-danger-fg) pl-3 text-xs text-(--status-danger-fg)">
					读取多策略组合失败：{describeApiError(portfoliosQuery.error)}
				</p>
			) : portfolios.length === 0 ? (
				<p className="border-y border-(--border-subtle) py-6 text-center text-xs text-(--text-secondary)">
					尚未创建多策略组合；点击右上角「+ 新建策略组合」绑定 2–5 条 Active 策略。
				</p>
			) : (
				<div className="divide-y divide-(--border-subtle) border-y border-(--border-subtle)">
					{portfolios.map((portfolio) => {
						const active = resolvedPortfolio?.portfolio_id === portfolio.portfolio_id;
						return (
							<article
								key={portfolio.portfolio_id}
								data-testid={`portfolio-card-${portfolio.portfolio_id}`}
								className={`flex flex-wrap items-center justify-between gap-3 px-2 py-2.5 text-xs ${
									active ? "border-l-2 border-l-(--brand-accent) bg-(--surface-canvas)" : ""
								}`}
							>
								<button
									type="button"
									onClick={() => {
										setSelectedPortfolioId(portfolio.portfolio_id);
										setNettedResult(null);
									}}
									className="min-w-0 flex-1 text-left focus-visible:outline-2 focus-visible:outline-(--border-focus)"
								>
									<div className="flex flex-wrap items-center gap-2">
										<h3 className="truncate text-sm font-semibold text-(--text-primary)">{portfolio.name}</h3>
										<span className="font-data text-xs uppercase text-(--text-tertiary)">{portfolio.status}</span>
										<span className="font-data text-(--text-secondary)">
											{portfolio.portfolio_id} · {WEIGHTING_LABELS[portfolio.weighting_mode]} ·{" "}
											{SYNC_LABELS[portfolio.rebalance_sync_mode]}
										</span>
									</div>
									<div className="mt-1 flex flex-wrap gap-2 text-(--text-secondary)">
										{portfolio.members.map((m) => (
											<span key={m.strategy_id} className="font-data">
												{m.strategy_name}
												{!m.enabled && " · 已停用"}
												{m.fixed_weight !== null ? ` (${(m.fixed_weight * 100).toFixed(0)}%)` : ""}
											</span>
										))}
									</div>
								</button>

								<div className="flex shrink-0 items-center gap-1.5">
									<Button
										type="button"
										size="xs"
										variant="outline"
										data-testid={`portfolio-edit-${portfolio.portfolio_id}`}
										onClick={() => openEditForm(portfolio)}
									>
										编辑
									</Button>
									{confirmDeleteId === portfolio.portfolio_id ? (
										<>
											<Button
												type="button"
												size="xs"
												data-testid={`portfolio-delete-confirm-${portfolio.portfolio_id}`}
												disabled={bindingPending}
												onClick={() => deleteMutation.mutate(portfolio.portfolio_id)}
											>
												确认删除
											</Button>
											<Button type="button" size="xs" variant="outline" onClick={() => setConfirmDeleteId(null)}>
												取消
											</Button>
										</>
									) : (
										<Button
											type="button"
											size="xs"
											variant="outline"
											data-testid={`portfolio-delete-${portfolio.portfolio_id}`}
											onClick={() => setConfirmDeleteId(portfolio.portfolio_id)}
										>
											删除
										</Button>
									)}
								</div>
							</article>
						);
					})}
				</div>
			)}

			{resolvedPortfolio && (
				<>
					<StrategyPortfolioAnalyticsSection
						portfolio={resolvedPortfolio}
						effectiveAsOf={effectiveAsOf}
						lookbackDays={lookbackDays}
						rollingWindow={rollingWindow}
						onLookbackDaysChange={setLookbackDays}
						onRollingWindowChange={setRollingWindow}
						isLoading={analyticsQuery.isLoading}
						error={analyticsQuery.error}
						data={analyticsQuery.data}
					/>
					<StrategyPortfolioNettingSection
						portfolio={resolvedPortfolio}
						capitalCny={capitalCny}
						onCapitalCnyChange={setCapitalCny}
						signalDate={signalDate}
						onSignalDateChange={setSignalDate}
						persistNetted={persistNetted}
						onPersistNettedChange={setPersistNetted}
						nettedPending={nettedSignalsMutation.isPending}
						nettedResult={nettedResult}
						onGenerateNettedSignals={() => nettedSignalsMutation.mutate()}
						jointStartDate={jointStartDate}
						onJointStartDateChange={setJointStartDate}
						jointEndDate={jointEndDate}
						onJointEndDateChange={setJointEndDate}
						jointHedgeProduct={jointHedgeProduct}
						onJointHedgeProductChange={setJointHedgeProduct}
						jointEnableGc001={jointEnableGc001}
						onJointEnableGc001Change={setJointEnableGc001}
						jointPending={jointSimMutation.isPending}
						jointResult={jointResult}
						onRunJointSim={() => jointSimMutation.mutate()}
					/>
				</>
			)}
		</div>
	);
}
