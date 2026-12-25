import { BacktestListPage } from "@/features/backtests";
import { BacktestCreateForm } from "./backtest-create-form";

export function BacktestCatalogPage({
	initialStatus = "all",
	initialCompareRuns,
	initialPinnedDate = null,
	onCompareSearchChange,
}: {
	readonly initialStatus?: "all" | "active" | undefined;
	readonly initialCompareRuns?: readonly string[] | undefined;
	readonly initialPinnedDate?: string | null | undefined;
	readonly onCompareSearchChange?:
		| ((next: { readonly runs: readonly string[]; readonly pinnedDate: string | null }) => void)
		| undefined;
}) {
	return (
		<BacktestListPage
			createForm={<BacktestCreateForm />}
			initialStatus={initialStatus}
			initialCompareRuns={initialCompareRuns}
			initialPinnedDate={initialPinnedDate}
			onCompareSearchChange={onCompareSearchChange}
		/>
	);
}
