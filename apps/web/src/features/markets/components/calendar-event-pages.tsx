import { type KeyboardEvent, useRef } from "react";
import { Button } from "@/components/ui/button";
import type { CalendarEventItemResponse } from "../api/calendar";

type Entry = CalendarEventItemResponse;

/** Keep the selected disclosure across refresh/reordering. Mount one small page per pane. */
export function useCalendarPage(
	scope: "当日" | "本月",
	rows: readonly Entry[],
	selection: string | undefined,
	select: (event: Entry) => void,
) {
	const size = scope === "当日" ? 8 : 20;
	const current = Math.max(
		0,
		rows.findIndex((row) => row.event_id === selection),
	);
	const start = Math.floor(current / size) * size;
	const nextFocus = useRef<string | null>(null);
	const move = (index: number) => {
		const target = rows[Math.max(0, Math.min(rows.length - 1, index))];
		if (!target) return;
		nextFocus.current = target.event_id;
		select(target);
	};
	function jumpButton(event: Entry, offset: number) {
		const index = start + offset;
		return {
			"aria-label": `${scope}第 ${index + 1} 项`,
			"aria-current": current === index,
			ref: (node: HTMLButtonElement | null) => {
				if (node && nextFocus.current === event.event_id) {
					nextFocus.current = null;
					node.focus();
				}
			},
			onClick: () => select(event),
			onKeyDown: (e: KeyboardEvent<HTMLButtonElement>) => {
				if (e.altKey || e.ctrlKey || e.metaKey) return;
				const targets: Readonly<Record<string, number>> = {
					Home: 0,
					End: rows.length - 1,
					ArrowDown: index + 1,
					ArrowUp: index - 1,
					PageDown: index + size,
					PageUp: index - size,
				};
				const target = targets[e.key];
				if (typeof target !== "number") return;
				e.preventDefault();
				move(target);
			},
		};
	}
	const pager =
		rows.length > size ? (
			<nav aria-label={`${scope}事件分页`} className="flex items-center justify-between gap-1 px-2 py-1 text-xs">
				<Button variant="ghost" size="xs" disabled={start === 0} onClick={() => move(start - size)}>
					上一页
				</Button>
				<span aria-live="polite" className="font-tabular text-(--text-secondary)">
					{start + 1}–{Math.min(start + size, rows.length)} / {rows.length}
				</span>
				<Button variant="ghost" size="xs" disabled={start + size >= rows.length} onClick={() => move(start + size)}>
					下一页
				</Button>
			</nav>
		) : null;
	return { items: rows.slice(start, start + size), pager, jumpButton, start };
}
