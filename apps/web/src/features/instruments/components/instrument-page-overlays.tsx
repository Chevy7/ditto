import { OverlayFactList, PageActionOverlay } from "@/components/domain/page-action-overlay";
import { Button } from "@/components/ui/button";

export type InstrumentOverlayId = "add-watchlist" | "send-research";

export const instrumentActions = [
	{ id: "add-watchlist", label: "加入自选" },
	{ id: "send-research", label: "发送研究" },
] as const;

const copy = {
	"add-watchlist": { title: "加入自选", description: "将标的 identity 保存到当前浏览器。", kind: "sheet" },
	"send-research": {
		title: "发送到研究",
		description: "携带 exact SelectionRun 与技术证据快照前往研究工作面，不创建实验。",
		kind: "sheet",
	},
} as const;

export function InstrumentPageOverlays({
	active,
	instrumentId,
	onAddWatchlist,
	onClose,
	selectionRunId,
	technicalSnapshotId,
}: {
	readonly active: InstrumentOverlayId | null;
	readonly instrumentId: string;
	readonly onAddWatchlist: () => void;
	readonly onClose: () => void;
	readonly selectionRunId?: string | undefined;
	readonly technicalSnapshotId?: string | null;
}) {
	if (!active) return null;
	const details = copy[active];
	const researchParams = new URLSearchParams({
		tab: "runs",
		contextType: "instrument",
		contextId: technicalSnapshotId ?? "",
		objective: "分析该技术证据并起草可回测策略假设",
	});
	const canOpenResearch = Boolean(selectionRunId && technicalSnapshotId);
	const actions =
		active === "add-watchlist" ? (
			<Button type="button" onClick={onAddWatchlist}>
				确认加入本机自选
			</Button>
		) : canOpenResearch ? (
			<a
				className="rounded-(--radius-sm) bg-(--brand-accent) px-3 py-2 text-xs font-medium text-(--brand-accent-fg)"
				href={`/research/agent?${researchParams.toString()}`}
			>
				打开 Research Agent
			</a>
		) : undefined;

	return (
		<PageActionOverlay {...details} open onClose={onClose} actions={actions}>
			<OverlayFactList
				facts={[
					["Instrument ID", instrumentId || "未报告"],
					["SelectionRun identity", selectionRunId ?? "未报告"],
					["Bar granularity", "daily"],
					["Snapshot identity", technicalSnapshotId ?? "未报告"],
					["写入范围", active === "add-watchlist" ? "localStorage" : "无"],
				]}
			/>
			{active === "send-research" && !canOpenResearch && (
				<p className="rounded-(--radius-md) border border-(--color-risk-warning)/40 bg-(--color-risk-warning)/5 p-3 text-xs leading-5 text-(--color-risk-warning-fg)">
					缺少 exact SelectionRun 或技术证据快照，发送研究入口保持阻断。请从选股器进入并等待技术证据加载完成。
				</p>
			)}
		</PageActionOverlay>
	);
}
