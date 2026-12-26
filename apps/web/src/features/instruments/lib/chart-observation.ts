import type { InstrumentDualContextResponse } from "../api/dual-context";

type ObservationContext = Pick<InstrumentDualContextResponse, "clock" | "next_trading_date" | "is_trading_day"> & {
	readonly candidate_object: Pick<
		NonNullable<InstrumentDualContextResponse["candidate_object"]>,
		"source" | "screening_phase" | "temporal_context"
	> | null;
};

export function chartObservation(
	context: ObservationContext,
	dailyCloseDate: string | null,
	halted: boolean,
	forming: boolean,
): string {
	const day = context.clock.as_of_date;
	const open = context.is_trading_day;
	const candidate = context.candidate_object;
	const next = context.next_trading_date;
	const onDay = dailyCloseDate === day;
	const note = [];
	if (halted) note.push("停牌");
	if (open === false) note.push(`${day.slice(5)} 休市`);
	if (open == null) note.push("日历待核");
	if (open && !onDay && !halted) {
		if (context.clock.phase === "POST_CLOSE") note.push(`待 ${day.slice(5)} 日线发布`);
		else if (forming) note.push(`${day.slice(5)} 盘中`);
	}
	const expected = open === false ? dailyCloseDate : day;
	if (candidate?.source === "screener") {
		const { basis_close_date: basis, earliest_executable_date: target } = candidate.temporal_context;
		if (candidate.screening_phase === "POST_CLOSE") {
			note.push(`${basis.slice(5)} 盘后候选已确认`);
		} else if ((dailyCloseDate && dailyCloseDate >= basis) || (context.clock.phase === "POST_CLOSE" && day >= basis)) {
			note.push(`未见 ${basis.slice(5)} 盘后确认`);
		} else {
			note.push(`待 ${basis.slice(5)} 收盘`);
		}
		note.push(target ? `最早 ${target.slice(5)}` : "执行日待核");
		if (expected && basis < expected) note.push(`${expected.slice(5)} 未见新候选`);
	} else {
		note.push(expected ? `${expected.slice(5)} 未见筛选候选` : "未见筛选候选");
	}
	if (open === false || (next && candidate?.source !== "screener"))
		note.push(next ? `下一交易日 ${next.slice(5)}` : "下个交易日待核");
	return note.join(" · ");
}
