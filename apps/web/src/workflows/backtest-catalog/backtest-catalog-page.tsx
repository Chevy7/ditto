import { BacktestListPage } from "@/features/backtest";
import { BacktestCreateForm } from "./backtest-create-form";

export function BacktestCatalogPage({ initialStatus = "all" }: { readonly initialStatus?: "all" | "active" }) {
	return <BacktestListPage createForm={<BacktestCreateForm />} initialStatus={initialStatus} />;
}
