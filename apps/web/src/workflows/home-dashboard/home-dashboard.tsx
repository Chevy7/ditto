import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { Button } from "@/components/ui/button";
import { manualAccountsQueryOptions, paperAccountsQueryOptions } from "@/features/portfolio";
import { useQueryClockStore } from "@/features/shell";
import { useSystemDataHealth } from "@/features/system";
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
			availableAccounts={availableAccounts}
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
