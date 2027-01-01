import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { Button } from "@/components/ui/button";
import { manualAccountsQueryOptions, paperAccountsQueryOptions } from "@/features/portfolio";
import { useQueryClockStore } from "@/features/shell";
import {
	formatReadinessDetail,
	statusLabelZh,
	useSystemDataHealth,
	useWaveInspection,
	WaveInspectionSummary,
} from "@/features/system";
import { HomePage as HomeView } from "@/features/today";
import { ActionDiagnostic } from "@/lib/error-boundary";
import { LinkedQuickChartWorkflow } from "@/workflows/quick-chart";

/** App composition for Today cockpit: binds available manual/paper accounts & LinkedQuickChartSplit. */
export function HomePage({
	initialSortMode = "risk",
	onSortModeChange,
}: {
	readonly initialSortMode?: "risk" | "pnl";
	readonly onSortModeChange?: (mode: "risk" | "pnl") => void;
} = {}) {
	const health = useSystemDataHealth();
	const { context, evidence } = useWaveInspection(health.isSuccess && !health.isPaused ? health.data : undefined);
	const live = useQueryClockStore((state) => state.mode === "live");
	const hasBoundary = useQueryClockStore((state) => !!state.liveDate);
	const manual = useQuery(manualAccountsQueryOptions({ staleTime: 60_000 }));
	const paper = useQuery(paperAccountsQueryOptions({ staleTime: 60_000 }));
	const availableAccounts = useMemo(
		() => [
			...(manual.data ?? []).map((a) => ({ accountId: a.account_id, name: a.account_name, kind: "manual" as const })),
			...(paper.data ?? []).map((a) => ({ accountId: a.account_id, name: a.account_name, kind: "paper" as const })),
		],
		[manual.data, paper.data],
	);
	const accountsDegraded = manual.isError || paper.isError;

	return (
		<HomeView
			signalHealth={health.isSuccess ? health.data : undefined}
			availableAccounts={availableAccounts}
			readiness={
				live && health.isSuccess && !health.isPaused && (health.data.use_readiness?.length || context) ? (
					<div className="border-b border-(--border-subtle) px-4 py-1.5 text-xs">
						{health.data.use_readiness && health.data.use_readiness.length > 0 && (
							<div
								data-testid="today-use-readiness-summary"
								className="mb-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-(--text-secondary)"
							>
								{health.data.use_readiness.map((item) => (
									<span
										key={item.use_key}
										data-testid={`today-use-${item.use_key}`}
										className={
											item.status === "lagging" || item.status === "blocked"
												? "font-medium text-(--status-warn-fg)"
												: undefined
										}
									>
										{item.label}
										{formatReadinessDetail(health.data.current_clock, item)}
									</span>
								))}
							</div>
						)}
						<details className="text-xs">
							<summary className="cursor-pointer">
								数据用途 · {health.data.current_clock.as_of_date}{" "}
								{health.data.current_clock.phase === "POST_CLOSE" ? "盘后" : "盘前"}
								{context && ` · 核对 ${context}`}
							</summary>
							{evidence && (
								<WaveInspectionSummary
									evidence={evidence}
									refreshing={health.isFetching}
									onRefresh={() => void health.refetch()}
								/>
							)}
							{health.data.use_readiness?.map((item) => (
								<p className="break-words py-1" key={item.use_key}>
									{item.label} · {statusLabelZh(item.status)} · {formatReadinessDetail(health.data.current_clock, item)}
								</p>
							))}
						</details>
					</div>
				) : null
			}
			accountsDegraded={accountsDegraded}
			accountsLoading={manual.isPending || paper.isPending}
			clockCheck={
				live && health.isError
					? { error: health.error, retry: () => void health.refetch(), retrying: health.isFetching }
					: live && !hasBoundary
						? "pending"
						: undefined
			}
			accountRecovery={
				accountsDegraded ? (
					<div className="flex flex-wrap items-center gap-2 p-2 text-xs">
						<span role="alert">账户目录未核实，暂停入账。</span>
						{(
							[
								["实盘", manual],
								["模拟", paper],
							] as const
						).map(([label, source]) =>
							source.isError ? (
								<div className="flex items-center gap-2" key={label}>
									<Button
										type="button"
										variant="outline"
										size="xs"
										disabled={source.isFetching}
										onClick={() => void source.refetch()}
									>
										重试{label}账户
									</Button>
									<ActionDiagnostic operation="account" error={source.error} />
								</div>
							) : null,
						)}
					</div>
				) : undefined
			}
			initialSortMode={initialSortMode}
			{...(onSortModeChange ? { onSortModeChange } : {})}
			renderQuickChartSplit={({ children, open, target, onClose, returnFocusEl }) => (
				<LinkedQuickChartWorkflow open={open} target={target} onClose={onClose} returnFocusEl={returnFocusEl ?? null}>
					{children}
				</LinkedQuickChartWorkflow>
			)}
		/>
	);
}
