import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError } from "@/api/errors";
import { Button } from "@/components/ui/button";
import { describeApiError } from "@/lib/api-error-text";
import { formatDisclosurePct } from "@/lib/format-market";
import {
	type CalendarDetailParams,
	type FetchMarketsCalendarParams,
	isCorporateCategory,
	type MarketsCalendarResponse,
} from "../api/calendar";
import { marketsQueries } from "../queries/markets-queries";

export function CalendarDisclosure({
	params,
	refresh,
}: {
	readonly params: CalendarDetailParams;
	readonly refresh: () => void;
}) {
	const [open, setOpen] = useState(false);
	const query = useQuery(marketsQueries.calendarDetail(params, open));
	const replaced = query.error instanceof ApiError && (query.error.status === 409 || query.error.status === 404);
	return (
		<div>
			<Button variant="outline" size="xs" aria-expanded={open} onClick={() => setOpen(!open)}>
				{open ? "收起披露全文" : "展开披露全文"}
			</Button>
			{open &&
				(query.isError ? (
					<div role="alert" className="text-(--status-warn-fg)">
						{replaced ? "原披露版本已变或不可取回，请刷新月历后重新选择。" : describeApiError(query.error)}
						<Button variant="ghost" size="xs" onClick={replaced ? refresh : () => void query.refetch()}>
							{replaced ? "刷新月历" : "重试全文"}
						</Button>
					</div>
				) : query.isPending ? (
					<p role="status">正在读取披露全文…</p>
				) : (
					<div className="space-y-1">
						{query.data.batches.length > 0 && (
							<p className="text-(--text-secondary)">
								不同批次可能重叠。判断是否达到 5% 前，请按公告核对实际解禁股数和公司总股本。
							</p>
						)}
						{query.data.batches.map((batch) => (
							<details key={batch.id}>
								<summary className="cursor-pointer text-(--text-link)">
									{batch.date ?? "公告日待核"} · {batch.shareType ?? "股份类型待核"}
								</summary>
								<p>
									{batch.records} 条来源记录 ·{" "}
									{batch.ratio == null ? "占比待核" : `占比 ${formatDisclosurePct(batch.ratio)}`}
								</p>
							</details>
						))}
						<p className="max-h-64 overflow-y-auto break-all whitespace-pre-wrap text-(--text-secondary)">
							{query.data.summary}
						</p>
					</div>
				))}
		</div>
	);
}

type Gap = MarketsCalendarResponse["unavailable_sources"][number];
const labels: Record<Gap, string> = {
	dividend: "现金分红",
	share_unlock: "限售解禁",
	earnings: "业绩",
	repurchase: "股份回购",
	holder_trade: "大股东增减持",
	holdings: "持仓与计划",
	prices: "解禁估值",
	instruments: "证券名称",
	personal: "个人备忘",
};
export function CalendarCoverage({
	gaps,
	params,
	boundary,
}: {
	readonly gaps: readonly Gap[];
	readonly params: FetchMarketsCalendarParams;
	readonly boundary: string | null;
}) {
	const client = useQueryClient();
	const retry = useMutation({
		mutationFn: async (gap: Gap) => {
			if (isCorporateCategory(gap) && !params.category) {
				const source = await client.fetchQuery(
					marketsQueries.calendar({ ...params, category: gap }, boundary, { staleTime: 0 }),
				);
				if (source.unavailable_sources.includes(gap)) throw new Error(`${labels[gap]}仍不可用`);
			}
			// A category read alone cannot establish a common plan, holdings and lake snapshot.
			await client.refetchQueries({
				queryKey: marketsQueries.calendar(params, boundary).queryKey,
				type: "active",
				exact: true,
			});
		},
	});
	const filterUnknown = params.holdingsOnly && gaps.includes("holdings");
	const incomplete = gaps.some((gap) => gap !== "prices" && gap !== "instruments");
	return (
		<div
			role="alert"
			className="flex flex-wrap items-center gap-2 border-t border-(--border-warning) bg-(--status-warn-bg) px-4 py-1.5 text-sm text-(--status-warn-fg)"
		>
			<span>
				{gaps.map((gap) => labels[gap]).join("、")}暂不可用。
				{filterUnknown
					? "无法核实持仓筛选，请重试或取消筛选。"
					: incomplete
						? "本月事件与持仓警示尚未核全。"
						: "部分标的资料或估值缺失。"}
			</span>
			{gaps.map((gap) => (
				<Button key={gap} variant="outline" size="xs" disabled={retry.isPending} onClick={() => retry.mutate(gap)}>
					重试{labels[gap]}
				</Button>
			))}
			{retry.isPending && <span role="status">正在核对…</span>}
			{retry.isError && <span>{describeApiError(retry.error)}</span>}
		</div>
	);
}
