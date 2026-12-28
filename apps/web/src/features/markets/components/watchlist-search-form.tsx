import { useInfiniteQuery } from "@tanstack/react-query";
import { useState } from "react";
import { describeApiError } from "@/lib/api-error-text";
import { marketsQueries } from "../queries/markets-queries";
import type { WatchlistSearchFn } from "./market-view-contracts";

export function WatchlistSearchForm({
	onAdd,
	savedIds,
	searchCatalog,
}: {
	readonly onAdd: (instrumentId: number) => void;
	readonly savedIds: readonly number[];
	readonly searchCatalog: WatchlistSearchFn;
}) {
	const [composing, setComposing] = useState(false);
	const [draft, setDraft] = useState("");
	const [term, setTerm] = useState("");
	const results = useInfiniteQuery(marketsQueries.watchlistSearch(term, searchCatalog));
	const items = results.data?.pages.flatMap((page) => page.items) ?? [];
	const total = results.data?.pages.at(0)?.total ?? 0;

	function submit(event: React.FormEvent): void {
		event.preventDefault();
		const next = draft.trim();
		if (composing || !next) return;
		if (next === term) {
			void results.refetch();
			return;
		}
		setTerm(next);
	}

	return (
		<div className="space-y-4">
			<form className="grid gap-1.5" onSubmit={submit}>
				<label className="grid gap-1 text-xs text-(--color-foreground-tertiary)">
					搜索代码或名称
					<input
						aria-label="搜索代码或名称"
						value={draft}
						onCompositionStart={() => setComposing(true)}
						onCompositionEnd={() => setComposing(false)}
						onChange={(event) => {
							const next = event.currentTarget.value;
							setDraft(next);
							if (next.trim() !== term) setTerm("");
						}}
						className="rounded-(--radius-3) border border-(--color-border-primary) bg-(--color-surface-1) px-3 py-2 text-sm text-(--color-foreground)"
						placeholder="例如 贵州茅台 / 600519 / 510300.SH"
					/>
				</label>
				<button
					type="submit"
					disabled={composing || draft.trim().length === 0}
					className="w-full rounded-(--radius-3) bg-(--action-primary-bg) px-3 py-2 text-sm font-medium text-(--action-primary-fg) transition-colors hover:bg-(--action-primary-hover) disabled:opacity-50"
				>
					检索
				</button>
			</form>
			{term.length > 0 && results.isLoading && (
				<p className="text-xs text-(--color-foreground-tertiary)">正在检索标的目录…</p>
			)}
			{term.length > 0 && results.isError && (
				<p role="alert" className="text-xs text-(--color-risk-warning-fg)">
					检索失败：{describeApiError(results.error)}。清单未修改，可重试。
				</p>
			)}
			{term.length > 0 && !results.isLoading && !results.isError && items.length === 0 && (
				<p role="alert" className="text-xs text-(--color-foreground-tertiary)">
					没有匹配的标的；请调整名称或代码后重试。
				</p>
			)}
			{term.length > 0 && !results.isLoading && !results.isError && items.length > 0 && (
				<>
					<p className="text-xs text-(--color-foreground-tertiary)" data-testid="watchlist-search-evidence">
						共 {total} 项 · 已加载 {items.length}
					</p>
					<ul className="divide-y divide-(--border-subtle) border-y border-(--border-subtle)" aria-label="候选结果">
						{items.map((candidate) => (
							<li key={candidate.instrument_id} className="flex items-center justify-between gap-3 py-2">
								<div className="min-w-0">
									<p className="truncate text-sm font-medium">{candidate.name}</p>
									<p className="truncate font-data text-xs text-(--color-foreground-tertiary)">
										{candidate.ticker} · {candidate.exchange} · {candidate.asset_class}
										{candidate.is_active ? "" : " · 已退出"}
									</p>
								</div>
								<button
									type="button"
									aria-label={`加入自选 ${candidate.name}`}
									disabled={savedIds.includes(candidate.instrument_id)}
									onClick={() => {
										onAdd(candidate.instrument_id);
										setDraft("");
										setTerm("");
									}}
									className="shrink-0 rounded-(--radius-3) border border-(--border-subtle) px-2 py-1 text-xs hover:bg-(--interaction-hover-subtle-bg) disabled:opacity-50"
								>
									{savedIds.includes(candidate.instrument_id) ? "已在自选" : "加入自选"}
								</button>
							</li>
						))}
					</ul>
					{results.hasNextPage && (
						<button
							type="button"
							onClick={() => void results.fetchNextPage()}
							disabled={results.isFetchingNextPage}
							className="w-full rounded-(--radius-3) border border-(--border-subtle) px-3 py-2 text-xs hover:bg-(--interaction-hover-subtle-bg) disabled:opacity-50"
						>
							{results.isFetchingNextPage ? "正在加载…" : "加载更多"}
						</button>
					)}
				</>
			)}
		</div>
	);
}
