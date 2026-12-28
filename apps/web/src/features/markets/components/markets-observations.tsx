import { IdentityText } from "@/components/ui/identity-text";
import type { marketObservations } from "../model/market-observations";

export function MarketsObservations({ model }: { readonly model: ReturnType<typeof marketObservations> }) {
	const { industry, etf, samples, yieldDetail, metrics } = model;
	return (
		<details className="border-b border-(--border-subtle) bg-(--surface-panel-base) px-4 py-1.5 text-xs text-(--text-secondary)">
			<summary className="w-fit cursor-pointer font-medium">核对市场数据</summary>
			<div className="grid gap-2 py-2 md:grid-cols-2">
				<div className="space-y-1">
					<p>{industry}</p>
					<p>{etf}</p>
					<p>{samples}</p>
					{yieldDetail && <p>{yieldDetail}</p>}
				</div>
				<div className="max-h-40 space-y-1 overflow-auto wrap-anywhere">
					{metrics.length === 0 ? (
						<p>市场模型暂无可核对的观测</p>
					) : (
						metrics.map((metric) => (
							<p key={metric.key}>
								{metric.detail} · <IdentityText value={metric.reference} />
							</p>
						))
					)}
				</div>
			</div>
		</details>
	);
}
