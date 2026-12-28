import { formatCnyCompact, formatDisclosurePct } from "@/lib/format-market";
import type { ShareFloatEvent } from "../api/instrument-risk";

function dailyPeak(events: readonly ShareFloatEvent[]) {
	let peak: ShareFloatEvent | undefined;
	for (const event of events) {
		if (event.float_ratio == null) return "占比待核";
		if (!peak || event.float_ratio > (peak.float_ratio ?? 0)) peak = event;
	}
	return peak ? `单日最高 ${formatDisclosurePct(peak.float_ratio)} · 解禁日 ${peak.float_date}` : null;
}

export function instrumentUnlocks(events: readonly ShareFloatEvent[]) {
	return {
		summary: dailyPeak(events),
		rows: events.map((event) => ({
			date: event.float_date,
			announcement: event.ann_date,
			holder: event.holder_name,
			shareType: event.share_type,
			ratio: formatDisclosurePct(event.float_ratio),
			shares: formatCnyCompact(event.float_share),
		})),
	};
}
