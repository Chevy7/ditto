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
	readonly onClear: () => void;
	readonly onClose: () => void;
}) {
	if (!active) return null;
	const isAdd = active === "add-instrument";
	return (
		<PageActionOverlay
			open
			kind={isAdd ? "drawer" : "alert-dialog"}
			title={isAdd ? "添加标的" : "批量删除自选"}
			description={
				isAdd ? "从真实 metadata 目录加入 SQLite 持久化自选清单。" : `将从 SQLite 自选清单移除 ${count} 个标的。`
			}
			onClose={onClose}
			actions={
				!isAdd ? (
					<>
						<Button type="button" variant="outline" onClick={onClose}>
							取消
						</Button>
						<Button type="button" variant="destructive" disabled={count === 0} onClick={onClear}>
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
					此操作将清空 SQLite Tier-1 自选清单（热备可恢复），不会删除服务端标的目录或历史行情数据。
				</p>
			)}
		</PageActionOverlay>
	);
}
