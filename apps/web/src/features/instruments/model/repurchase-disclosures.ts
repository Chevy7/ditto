import type { RepurchaseEvent } from "../api/instrument-risk";

const decimal = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 });

const DISCLOSURE_STATUS_LABELS: Readonly<Record<string, string>> = {
	unresolved: "披露关系待核",
	revision: "更正披露",
	superseded: "原披露已更正",
};

export function repurchaseDisclosures(events: readonly RepurchaseEvent[]) {
	return events.map((event) => {
		const { ann_date, proc, end_date, exp_date, amount, vol, event_key, disclosure_status } = event;
		const statusLabel = disclosure_status ? (DISCLOSURE_STATUS_LABELS[disclosure_status] ?? null) : null;
		return {
			key:
				event_key && event_key.length > 0
					? event_key
					: JSON.stringify([ann_date, proc, end_date, exp_date, amount, vol]),
			stage: proc,
			disclosureStatus: disclosure_status ?? null,
			detail: [
				`公告 ${ann_date}`,
				end_date && `进度截至 ${end_date}`,
				exp_date && `期限至 ${exp_date}`,
				amount == null ? "金额待核" : `金额 ${decimal.format(amount)} 元`,
				vol == null ? "数量待核" : `数量 ${decimal.format(vol)} 股`,
				statusLabel,
			]
				.filter(Boolean)
				.join(" · "),
		};
	});
}
