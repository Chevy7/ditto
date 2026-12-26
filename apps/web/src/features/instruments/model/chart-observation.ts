import type { InstrumentDualContextResponse } from "../api/dual-context";

type ObservationContext = Pick<InstrumentDualContextResponse, "clock" | "next_trading_date" | "is_trading_day"> & {
	readonly candidate_object: Pick<
		NonNullable<InstrumentDualContextResponse["candidate_object"]>,
		"source" | "screening_phase" | "temporal_context"
	> | null;
};

type ReadState = "loading" | "error" | "settled";

export function chartObservationTarget(context: ObservationContext | null | undefined, dailyCloseDate: string | null) {
	const day = context?.clock.as_of_date;
	const run = context?.candidate_object?.source === "screener" ? context.candidate_object.temporal_context : null;
	const basis = run?.basis_close_date ?? dailyCloseDate;
	const target = run ? run.earliest_executable_date : context?.next_trading_date;
	const currentRun = run && run.observation_date === day && context?.is_trading_day === true;
	const expectedTarget = currentRun && run.basis_close_date < run.observation_date ? day : context?.next_trading_date;
	const ready = Boolean(
		context?.is_trading_day != null &&
			basis &&
			target &&
			basis < target &&
			target === expectedTarget &&
			(!run || currentRun || (context.is_trading_day === false && basis === dailyCloseDate)),
	);
	return { basis, target, ready };
}

export function transferCalendarIssue(
	context: ObservationContext | undefined | null,
	clockDay: string | null,
	executionDay: string | null | undefined,
) {
	if (context?.is_trading_day == null) return "交易日历待核，仅供核对";
	if (!context.is_trading_day) return "休市，仅供核对";
	if (context.clock.as_of_date !== clockDay || executionDay !== clockDay) return "非当前交易日计划，仅供核对";
	return null;
}

export function chartObservation(
	context: ObservationContext,
	dailyCloseDate: string | null,
	{
		halted = false,
		forming = false,
		dailyState = "settled",
	}: { halted?: boolean; forming?: boolean; dailyState?: ReadState } = {},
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
		if (forming) note.push(`${day.slice(5)} 盘中`);
		else if (dailyState !== "settled") note.push(dailyState === "loading" ? "日线读取中" : "日线读取失败");
		else if (context.clock.phase === "POST_CLOSE") note.push(`待 ${day.slice(5)} 日线发布`);
	}
	const expected = open === false ? dailyCloseDate : day;
	if (candidate?.source === "screener") {
		const {
			observation_date: observed,
			basis_close_date: basis,
			earliest_executable_date: target,
		} = candidate.temporal_context;
		if (candidate.screening_phase === "POST_CLOSE") {
			note.push(`${basis.slice(5)} 盘后候选已确认`);
		} else if (candidate.screening_phase === "PRE_OPEN" && basis < observed) {
			note.push(`${observed.slice(5)} 盘前候选 · 依据 ${basis.slice(5)} 收盘`);
		} else if ((dailyCloseDate && dailyCloseDate >= basis) || (context.clock.phase === "POST_CLOSE" && day >= basis)) {
			note.push(`未见 ${basis.slice(5)} 盘后确认`);
		} else {
			note.push(`待 ${basis.slice(5)} 收盘`);
		}
		note.push(target ? `最早 ${target.slice(5)}` : "执行日待核");
		if (expected && observed < expected) note.push(`${expected.slice(5)} 未见新候选`);
	} else {
		note.push(expected ? `${expected.slice(5)} 未见筛选候选` : "未见筛选候选");
	}
	if (open === false || (next && candidate?.source !== "screener"))
		note.push(next ? `下一交易日 ${next.slice(5)}` : "下个交易日待核");
	return note.join(" · ");
}
