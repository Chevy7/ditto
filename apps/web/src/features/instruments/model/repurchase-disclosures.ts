import type { RepurchaseEvent } from "../api/instrument-risk";

const decimal = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 });

export function repurchaseDisclosures(events: readonly RepurchaseEvent[]) {
	return events.map((event) => {
		const { ann_date, proc, end_date, exp_date, amount, vol } = event;
		return {
			key: JSON.stringify([ann_date, proc, end_date, exp_date, amount, vol]),
			stage: proc,
			detail: [
				`公告 ${ann_date}`,
				end_date && `进度截至 ${end_date}`,
				exp_date && `期限至 ${exp_date}`,
				amount == null ? "金额待核" : `金额 ${decimal.format(amount)} 元`,
				vol == null ? "数量待核" : `数量 ${decimal.format(vol)} 股`,
			]
				.filter(Boolean)
				.join(" · "),
		};
	});
}
