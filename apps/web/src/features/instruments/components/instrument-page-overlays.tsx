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
		description: "携带标的与技术证据快照前往因子实验室，不修改既有策略或账户。",
		kind: "sheet",
	},
} as const;

export function InstrumentPageOverlays({
	active,
	instrumentId,
	observeDate,
	onAddWatchlist,
	onClose,
	technicalSnapshotId,
}: {
	readonly active: InstrumentOverlayId | null;
	readonly instrumentId: string;
	readonly observeDate?: string | undefined;
	readonly onAddWatchlist: () => void;
	readonly onClose: () => void;
	readonly technicalSnapshotId?: string | null;
}) {
	if (!active) return null;
	const details = copy[active];
	const researchParams = new URLSearchParams({
		instrumentId,
		...(observeDate ? { observeDate } : {}),
		...(technicalSnapshotId ? { technicalSnapshotId } : {}),
	});
	const canOpenResearch = Boolean(technicalSnapshotId);
	const actions =
		active === "add-watchlist" ? (
			<Button type="button" onClick={onAddWatchlist}>
				确认加入本机自选
			</Button>
		) : canOpenResearch ? (
			<a
				className="rounded-(--radius-sm) bg-(--action-primary-bg) px-3 py-2 text-xs font-medium text-(--action-primary-fg) transition-colors hover:bg-(--action-primary-hover) focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-(--border-focus)"
				href={`/research/factors?${researchParams.toString()}`}
			>
				打开因子实验室
			</a>
		) : undefined;

	return (
		<PageActionOverlay {...details} open onClose={onClose} actions={actions}>
			<OverlayFactList
				facts={[
					["Instrument ID", instrumentId || "未报告"],
					["Observation Date", observeDate ?? "QueryClock 锚定"],
					["Bar granularity", "daily"],
					["Snapshot identity", technicalSnapshotId ?? "未报告"],
					["写入范围", active === "add-watchlist" ? "localStorage" : "无"],
				]}
			/>
			{active === "send-research" && !canOpenResearch && (
				<p className="rounded-(--radius-md) border border-(--color-risk-warning)/40 bg-(--color-risk-warning)/5 p-3 text-xs leading-5 text-(--color-risk-warning-fg)">
					缺少技术证据快照，发送研究入口保持阻断。请切换至「技术证据」标签页等待快照加载完成。
				</p>
			)}
		</PageActionOverlay>
	);
}
