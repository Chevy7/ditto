import type { ReactNode } from "react";
import { PageActionOverlay } from "@/components/domain/page-action-overlay";
import { Button } from "@/components/ui/button";

export type WatchlistOverlayId = "add-instrument" | "bulk-delete";

export function WatchlistOverlay({
	active,
	addForm,
	count,
	onClear,
	onClose,
}: {
	readonly active: WatchlistOverlayId | null;
	readonly addForm: ReactNode;
	readonly count: number;
	readonly onClear: (() => void) | undefined;
	readonly onClose: () => void;
}) {
	if (!active) return null;
	const isAdd = active === "add-instrument";
	return (
		<PageActionOverlay
			open
			kind={isAdd ? "drawer" : "alert-dialog"}
			title={isAdd ? "添加标的" : "批量删除自选"}
			description={isAdd ? "从标的目录加入本机自选清单。" : `将从自选清单移除 ${count} 个标的。`}
			onClose={onClose}
			actions={
				!isAdd ? (
					<>
						<Button type="button" variant="outline" onClick={onClose}>
							取消
						</Button>
						<Button type="button" variant="destructive" disabled={count === 0 || !onClear} onClick={onClear}>
							确认清空
						</Button>
					</>
				) : undefined
			}
		>
			{isAdd ? (
				addForm
			) : (
				<p className="rounded-(--radius-md) border border-(--color-risk-warning)/40 bg-(--color-risk-warning)/5 p-3 text-xs leading-5 text-(--color-risk-warning-fg)">
					{onClear
						? "此操作将清空本机自选清单（热备可恢复），不会删除标的目录或历史行情数据。"
						: "清单正在更新或尚未核实。取消后请重新核对清单。"}
				</p>
			)}
		</PageActionOverlay>
	);
}
