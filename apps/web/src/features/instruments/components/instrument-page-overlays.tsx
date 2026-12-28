import { OverlayFactList, PageActionOverlay } from "@/components/domain/page-action-overlay";
import { Button } from "@/components/ui/button";
import type { TechnicalResearchEvidence } from "../model/technical-evidence";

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
	observeDate: requestedDate,
	onAddWatchlist,
	onClose,
	technicalEvidence,
}: {
	readonly active: InstrumentOverlayId | null;
	readonly instrumentId: string;
	readonly observeDate?: string | undefined;
	readonly onAddWatchlist: () => void;
	readonly onClose: () => void;
	readonly technicalEvidence: TechnicalResearchEvidence | null;
}) {
	if (!active) return null;
	const details = copy[active];
	const technicalSnapshotId = technicalEvidence?.snapshotId;
	const observeDate = technicalEvidence?.observeDate ?? (active === "add-watchlist" ? requestedDate : undefined);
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
					["标的编号", instrumentId || "未报告"],
					["观测日期", observeDate ?? "按查询时钟"],
					["K 线周期", "日线"],
					["快照身份", technicalSnapshotId ?? "未报告"],
					["写入范围", active === "add-watchlist" ? "本机存储" : "无"],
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
