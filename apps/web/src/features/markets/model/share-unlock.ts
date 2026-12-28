import { formatDisclosurePct } from "@/lib/format-market";
import type { CalendarEventItemResponse } from "../api/calendar";

function formatCnyCompact(value: number): string {
	if (Math.abs(value) >= 1e8) return `¥${(value / 1e8).toFixed(2)}亿`;
	if (Math.abs(value) >= 1e4) return `¥${(value / 1e4).toFixed(2)}万`;
	return `¥${new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 }).format(Math.round(value))}`;
}

export function calendarUnlock(event: CalendarEventItemResponse) {
	if (event.category !== "share_unlock" && event.category !== "unlock") return null;
	return {
		shares: event.float_share?.toLocaleString("zh-CN") ?? "—",
		ratio: formatDisclosurePct(event.float_ratio),
		estimate:
			event.estimated_unlock_value_cny == null
				? "估值待核"
				: `约 ${formatCnyCompact(event.estimated_unlock_value_cny)}`,
	};
}
