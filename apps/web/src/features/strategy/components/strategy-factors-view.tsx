import { DittoTable, type DittoTableColumn } from "@/components/data";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { DittoErrorBoundary } from "@/lib/error-boundary";
import { useStrategy } from "../hooks/use-strategy";

interface StrategyFactorsViewProps {
	readonly id: string;
}

interface StrategyFactorRow {
	readonly factor: string;
	readonly weight: number | undefined;
}

const STRATEGY_FACTOR_COLUMNS: readonly DittoTableColumn<StrategyFactorRow>[] = [
	{
		id: "factor",
		header: "Factor ID",
		sticky: true,
		alwaysVisible: true,
		sortable: true,
		sortKey: "factor",
		render: (row) => <span className="font-data text-(--color-foreground)">{row.factor}</span>,
	},
	{
		id: "weight",
		header: "权重",
		numeric: true,
		sortable: true,
		sortKey: "weight",
		render: (row) => <span className="font-data text-(--color-foreground-secondary)">{row.weight ?? "—"}</span>,
	},
	{
		id: "diagnostics",
		header: "诊断",
		numeric: true,
		render: (row) => (
			<a
				href={`/research/factors?factor=${encodeURIComponent(row.factor)}`}
				aria-label={`分析 ${row.factor}`}
				className="text-(--color-accent) hover:underline"
			>
				打开分析
			</a>
		),
	},
];

function StrategyFactorsViewContent({ id }: StrategyFactorsViewProps) {
	const { data, isLoading, isError } = useStrategy(id);

	if (isLoading) return <LoadingSkeleton />;
	if (isError || !data) throw new Error("Failed to load strategy factors");

	const rows: StrategyFactorRow[] = data.spec.signalExpressions.map((factor, index) => ({
		factor,
		weight: data.spec.signalWeights[index],
	}));

	return (
		<div className="p-3">
			<section
				aria-label="因子配置"
				className="overflow-hidden rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-2)"
			>
				<header className="flex items-center justify-between border-b border-(--color-border-subtle) px-4 py-3">
					<div>
						<h2 className="text-sm font-semibold text-(--color-foreground)">因子配置</h2>
						<p className="mt-1 text-xs text-(--color-foreground-secondary)">
							来自当前服务端策略 spec；诊断证据请进入因子实验室并绑定完整 PIT 范围。
						</p>
					</div>
					<span className="font-data text-xs text-(--color-foreground-secondary)">
						{data.spec.signalExpressions.length} 项
					</span>
				</header>
				{rows.length > 0 ? (
					<DittoTable
						tableId="strategy-factors"
						caption="策略因子"
						tableAriaLabel="策略因子"
						rows={rows}
						columns={STRATEGY_FACTOR_COLUMNS}
						getRowKey={(row) => row.factor}
						showPresetBar={false}
					/>
				) : (
					<p className="p-4 text-sm text-(--color-foreground-secondary)">当前策略未定义 signal expression。</p>
				)}
			</section>
		</div>
	);
}

export function StrategyFactorsView(props: StrategyFactorsViewProps) {
	return (
		<DittoErrorBoundary>
			<StrategyFactorsViewContent {...props} />
		</DittoErrorBoundary>
	);
}
