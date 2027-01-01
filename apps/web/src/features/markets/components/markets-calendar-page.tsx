import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useMemo, useRef, useState } from "react";
import { type InstrumentAutocompleteOption, ShareConservationScale } from "@/components/data";
import { HistoricalIndependentBanner } from "@/components/domain";
import { WorkspaceSplitLayout } from "@/components/layout";
import { Button } from "@/components/ui/button";
import { DittoCheckbox } from "@/components/ui/ditto-checkbox";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { useNavigationTrailStore } from "@/features/navigation";
import { toQueryClockParams, useQueryClockStore } from "@/features/shell";
import { describeApiError } from "@/lib/api-error-text";
import { shanghaiTodayIso } from "@/lib/format-market";
import { instrumentFallbackLabels } from "@/lib/instrument-label";
import {
	type CalendarEventItemResponse,
	createCalendarCustomEvent,
	deleteCalendarCustomEvent,
	isCorporateCategory,
	marketsCalendarKeys,
	updateCalendarCustomEvent,
} from "../api/calendar";
import { calendarUnlock } from "../model/share-unlock";
import { marketsQueries } from "../queries/markets-queries";
import { CalendarCoverage, CalendarDisclosure } from "./calendar-disclosure";
import { useCalendarPage } from "./calendar-event-pages";
import { CalendarPersonalEventDrawer } from "./markets-calendar-drawer";

export interface MarketsCalendarPageProps {
	readonly initialMonth?: string | undefined;
	readonly accountId?: string | undefined;
}

type CategoryFilter = "all" | "macro" | "dividend" | "unlock" | "earnings" | "personal";

const CATEGORY_OPTIONS: readonly { readonly value: CategoryFilter; readonly label: string }[] = [
	{ value: "all", label: "全部" },
	{ value: "macro", label: "宏观" },
	{ value: "dividend", label: "分红" },
	{ value: "unlock", label: "解禁" },
	{ value: "earnings", label: "业绩" },
	{ value: "personal", label: "个人备忘" },
];

const CATEGORY_LABELS: Readonly<Record<string, string>> = {
	fomc: "美联储议息",
	lpr: "LPR 报价",
	cpi_ppi: "通胀 CPI/PPI",
	pmi: "PMI",
	dividend: "现金分红",
	share_unlock: "限售解禁",
	earnings: "业绩",
	repurchase: "股份回购",
	holder_trade: "大股东增减持",
	personal: "个人备忘",
	research: "调研纪要",
	rebalance: "调仓复查",
};

const SHORT_KEYWORD_PATTERNS: readonly (readonly [RegExp, string])[] = [
	[/(?<![A-Za-z])CPI(?![A-Za-z])/i, "CPI"],
	[/(?<![A-Za-z])PPI(?![A-Za-z])/i, "PPI"],
	[/(?<![A-Za-z])LPR(?![A-Za-z])/i, "LPR"],
	[/(?<![A-Za-z])PMI(?![A-Za-z])/i, "PMI"],
	[/(?<![A-Za-z])MLF(?![A-Za-z])/i, "MLF"],
	[/(?<![A-Za-z])GDP(?![A-Za-z])/i, "GDP"],
	[/(?<![A-Za-z])FOMC(?![A-Za-z])|美联储/i, "FOMC"],
];

const SHORT_CATEGORY_KEYWORDS: Readonly<Record<string, string>> = {
	fomc: "FOMC",
	lpr: "LPR",
	cpi_ppi: "CPI/PPI",
	pmi: "PMI",
	mlf: "MLF",
	gdp: "GDP",
	dividend: "分红",
	share_unlock: "解禁",
	earnings: "业绩",
	repurchase: "回购",
	holder_trade: "增减持",
};

function calendarCellKeyword(ev: CalendarEventItemResponse): string {
	for (const [pattern, label] of SHORT_KEYWORD_PATTERNS) {
		if (pattern.test(ev.title)) return label;
	}
	const fromCategory = SHORT_CATEGORY_KEYWORDS[ev.category];
	if (fromCategory) return fromCategory;
	return ev.title;
}

const WEEKDAY_HEADERS = ["一", "二", "三", "四", "五", "六", "日"] as const;

function parseMonth(monthIso: string): { readonly year: number; readonly month: number } {
	const match = /^(\d{4})-(\d{2})$/.exec(monthIso);
	const parsedMonth = match ? Number(match[2]) : Number.NaN;
	if (!match || parsedMonth < 1 || parsedMonth > 12) {
		const today = shanghaiTodayIso();
		return { year: Number(today.slice(0, 4)), month: Number(today.slice(5, 7)) };
	}
	return { year: Number(match[1]), month: parsedMonth };
}

function shiftMonth(monthIso: string, delta: number): string {
	const { year, month } = parseMonth(monthIso);
	const d = new Date(Date.UTC(year, month - 1 + delta, 1));
	return `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, "0")}`;
}

function monthBounds(monthIso: string) {
	const { year, month } = parseMonth(monthIso);
	const first = new Date(Date.UTC(year, month - 1, 1));
	const last = new Date(Date.UTC(year, month, 0));
	const daysInMonth = last.getUTCDate();
	const firstWeekdayMon0 = (first.getUTCDay() + 6) % 7;
	return {
		startDate: `${monthIso}-01`,
		endDate: `${monthIso}-${String(daysInMonth).padStart(2, "0")}`,
		daysInMonth,
		firstWeekdayMon0,
	};
}

function countdownLabel(daysRemaining: number): string {
	if (daysRemaining === 0) return "今天";
	if (daysRemaining > 0) return `${daysRemaining} 天后`;
	return `${Math.abs(daysRemaining)} 天前`;
}

function overlappingHoldings(events: readonly CalendarEventItemResponse[]) {
	const counts = new Map<number, number>();
	let max = 0;
	for (const event of events) {
		if (!event.holding_alert_active || event.instrument_id == null) continue;
		const next = (counts.get(event.instrument_id) ?? 0) + 1;
		counts.set(event.instrument_id, next);
		max = Math.max(max, next);
	}
	return max > 1 ? max : 0;
}

export function MarketsCalendarPage({ initialMonth, accountId }: MarketsCalendarPageProps = {}) {
	const queryClient = useQueryClient();
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const clockPhase = useQueryClockStore((s) => s.phase);
	const clockLiveDate = useQueryClockStore((s) => s.liveDate);
	const clockLivePhase = useQueryClockStore((s) => s.livePhase);
	const isHistorical = clockMode === "historical";
	const snapshotClock = toQueryClockParams({ mode: clockMode, asOfDate: clockAsOfDate, phase: clockPhase });

	const anchorDate = (isHistorical ? clockAsOfDate : clockLiveDate) || shanghaiTodayIso();
	const [monthIso, setMonthIso] = useState<string>(() => initialMonth ?? anchorDate.slice(0, 7));
	const [restore] = useState(() => {
		const frame = useNavigationTrailStore.getState().pendingRestore;
		return frame?.route === "/markets/calendar" &&
			(!frame.search?.["month"] || frame.search["month"] === monthIso) &&
			(frame.search?.["account_id"] ?? undefined) === accountId
			? frame
			: null;
	});
	const focusOnReturn = useRef(restore?.selectionKey);
	const [category, setCategory] = useState<CategoryFilter>(
		() => CATEGORY_OPTIONS.find((opt) => opt.value === restore?.groupKey?.split("|")[0])?.value ?? "all",
	);
	const [holdingsOnly, setHoldingsOnly] = useState(restore?.groupKey?.endsWith("|holdings") ?? false);
	const [selectedByDay, setSelectedByDay] = useState<Readonly<Record<string, string>>>({});
	const [selectedDate, setSelectedDate] = useState<string | null>(null);
	const [drawerOpen, setDrawerOpen] = useState(false);
	const [editingEventId, setEditingEventId] = useState<string | null>(null);
	const [formDate, setFormDate] = useState<string>(() => `${initialMonth ?? anchorDate.slice(0, 7)}-15`);
	const [formTitle, setFormTitle] = useState("");
	const [formCategory, setFormCategory] = useState("personal");
	const [formInstrument, setFormInstrument] = useState<InstrumentAutocompleteOption | null>(null);
	const [formNotes, setFormNotes] = useState("");
	const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
	const [feedback, setFeedback] = useState<{ readonly kind: "ok" | "error"; readonly text: string } | null>(null);

	const bounds = useMemo(() => monthBounds(monthIso), [monthIso]);
	const calendarParams = useMemo(
		() => ({
			startDate: bounds.startDate,
			endDate: bounds.endDate,
			asOfDate: snapshotClock?.as_of_date,
			phase: snapshotClock?.phase,
			accountId,
			category: category === "all" ? undefined : category,
			holdingsOnly,
		}),
		[
			accountId,
			bounds.endDate,
			bounds.startDate,
			category,
			holdingsOnly,
			snapshotClock?.as_of_date,
			snapshotClock?.phase,
		],
	);

	const liveBoundaryKey = snapshotClock || !clockLiveDate ? null : `${clockLiveDate}|${clockLivePhase}`;
	const calendarQuery = useQuery(marketsQueries.calendar(calendarParams, liveBoundaryKey));
	const snapshot = calendarQuery.data;
	const gaps = snapshot?.unavailable_sources ?? [];
	const incomplete = gaps.some((source) => source !== "prices" && source !== "instruments");
	const verified = Boolean(snapshot) && !incomplete && !calendarQuery.isError;
	const countLabel = (n: number) => (verified ? `${n} 项` : snapshot && n > 0 ? `已读 ${n} 项` : "待核");
	const todayIso = isHistorical ? null : (calendarQuery.data?.clock.as_of_date ?? null);

	const resetForm = () => {
		setEditingEventId(null);
		setFormTitle("");
		setFormInstrument(null);
		setFormNotes("");
	};

	const saveEventMutation = useMutation({
		mutationFn: async () => {
			if (isHistorical) throw new Error("历史快照只读模式下不可写入个人事件");
			const trimmedTitle = formTitle.trim();
			if (!trimmedTitle) throw new Error("请填写事件标题");
			const validInst = formInstrument?.instrumentId ?? null;
			if (editingEventId) {
				return updateCalendarCustomEvent(editingEventId, {
					event_date: formDate,
					title: trimmedTitle,
					category: formCategory,
					instrument_id: validInst,
					clear_instrument_id: validInst === null,
					notes: formNotes.trim(),
				});
			}
			return createCalendarCustomEvent({
				event_date: formDate,
				title: trimmedTitle,
				category: formCategory,
				instrument_id: validInst,
				notes: formNotes.trim(),
			});
		},
		onSuccess: (saved) => {
			setFeedback({
				kind: "ok",
				text: editingEventId ? `已更新个人事件「${saved.title}」` : `已添加个人事件「${saved.title}」`,
			});
			resetForm();
			setDrawerOpen(false);
			void queryClient.invalidateQueries({ queryKey: marketsCalendarKeys.all });
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: `保存事件失败：${describeApiError(err)}` });
		},
	});

	const deleteEventMutation = useMutation({
		mutationFn: async (eventId: string) => {
			if (isHistorical) throw new Error("历史快照只读模式下不可删除个人事件");
			return deleteCalendarCustomEvent(eventId);
		},
		onSuccess: () => {
			setConfirmDeleteId(null);
			setFeedback({ kind: "ok", text: "已删除个人日历事件。" });
			void queryClient.invalidateQueries({ queryKey: marketsCalendarKeys.all });
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: `删除失败：${describeApiError(err)}` });
		},
	});

	const events = useMemo(() => {
		const raw = calendarQuery.data?.events ?? [];
		return [...raw].sort(
			(a, b) =>
				a.days_remaining - b.days_remaining ||
				a.event_date.localeCompare(b.event_date) ||
				Number(b.holding_alert_active) - Number(a.holding_alert_active),
		);
	}, [calendarQuery.data?.events]);

	const eventsByDate = useMemo(() => {
		const map = new Map<string, CalendarEventItemResponse[]>();
		for (const ev of events) {
			const list = map.get(ev.event_date) ?? [];
			list.push(ev);
			map.set(ev.event_date, list);
		}
		return map;
	}, [events]);

	const restored = restore?.selectionKey ? events.find((ev) => ev.event_id === restore.selectionKey) : undefined;
	const validSelectedDate =
		selectedDate !== null && selectedDate >= bounds.startDate && selectedDate <= bounds.endDate ? selectedDate : null;
	const firstHolding = events.find((item) => item.holding_alert_active && item.days_remaining >= 0);
	const activeSelectedDate =
		validSelectedDate ??
		restored?.event_date ??
		firstHolding?.event_date ??
		events.find((item) => item.days_remaining >= 0)?.event_date ??
		events[0]?.event_date ??
		bounds.startDate;
	const selectedDayEvents = eventsByDate.get(activeSelectedDate) ?? [];
	const overlaps = overlappingHoldings(selectedDayEvents);
	const selectedId =
		selectedByDay[activeSelectedDate] ?? (activeSelectedDate === restored?.event_date ? restored.event_id : undefined);
	const selectEvent = (event: CalendarEventItemResponse) => {
		setSelectedDate(event.event_date);
		setSelectedByDay((before) => ({ ...before, [event.event_date]: event.event_id }));
	};
	const dayPage = useCalendarPage("当日", selectedDayEvents, selectedId, selectEvent);
	const monthPage = useCalendarPage(
		"本月",
		events,
		selectedId ?? (validSelectedDate ? selectedDayEvents[0]?.event_id : undefined),
		selectEvent,
	);

	const startEditing = (ev: CalendarEventItemResponse) => {
		setEditingEventId(ev.event_id);
		setFormDate(ev.event_date);
		setFormTitle(ev.title);
		setFormCategory(ev.category || "personal");
		const labels = ev.instrument_id ? instrumentFallbackLabels(ev.instrument_id, ev.ticker) : null;
		setFormInstrument(
			ev.instrument_id && labels
				? { instrumentId: ev.instrument_id, tsCode: labels.tsCode, name: ev.instrument_name ?? labels.name }
				: null,
		);
		setFormNotes(ev.notes ?? "");
		setDrawerOpen(true);
	};

	const gridCells = useMemo(() => {
		const cells: { readonly key: string; readonly iso: string | null; readonly dayNum: number | null }[] = [];
		for (let i = 0; i < bounds.firstWeekdayMon0; i += 1) {
			cells.push({ key: `pad-start-${i}`, iso: null, dayNum: null });
		}
		for (let day = 1; day <= bounds.daysInMonth; day += 1) {
			const iso = `${monthIso}-${String(day).padStart(2, "0")}`;
			cells.push({ key: iso, iso, dayNum: day });
		}
		return cells;
	}, [bounds.daysInMonth, bounds.firstWeekdayMon0, monthIso]);

	const headerNode = (
		<div className="flex flex-col">
			<header
				data-info-level="l1"
				data-info-unit="markets-calendar-header"
				className="flex flex-wrap items-center justify-between gap-2 px-4 py-2 text-sm"
			>
				<div className="flex flex-wrap items-center gap-3">
					<h1 className="ditto-page-title font-semibold text-(--text-primary)">事件日历</h1>
					<SegmentedControl
						ariaLabel="事件类别筛选"
						value={category}
						onValueChange={setCategory}
						options={CATEGORY_OPTIONS}
					/>
					<DittoCheckbox checked={holdingsOnly} onCheckedChange={setHoldingsOnly} label="仅看持仓关联" />
					{isHistorical && (
						<span
							data-testid="calendar-historical-notice"
							className="rounded-(--radius-2) border border-(--border-warning) bg-(--status-warn-bg) px-2 py-0.5 font-medium text-(--status-warn-fg)"
						>
							独立时段 · 账本与计划只读（as_of {clockAsOfDate}）
						</span>
					)}
				</div>

				<div className="flex flex-wrap items-center gap-2">
					<span className="font-tabular text-(--text-secondary)">
						持仓警示{" "}
						<strong className="text-(--text-primary)">
							{verified ? (snapshot?.active_holding_alert_count ?? "待核") : "待核"}
						</strong>
						{" · "}已退出保留 {verified ? (snapshot?.exited_holding_event_count ?? "待核") : "待核"}
					</span>
					<div className="inline-flex items-center overflow-hidden rounded-(--radius-3) border border-(--border-default)">
						<button
							type="button"
							aria-label="上一月"
							onClick={() => {
								setSelectedDate(null);
								setSelectedByDay({});
								setMonthIso((prev) => shiftMonth(prev, -1));
							}}
							className="inline-flex h-7 items-center bg-(--surface-panel-base) px-2 text-(--text-primary) hover:bg-(--surface-hover)"
						>
							<DittoIcon name="caret-left" size={13} />
						</button>
						<span className="flex h-7 items-center bg-(--surface-canvas) px-2.5 font-data font-medium text-(--text-primary)">
							{monthIso}
						</span>
						<button
							type="button"
							aria-label="下一月"
							onClick={() => {
								setSelectedDate(null);
								setSelectedByDay({});
								setMonthIso((prev) => shiftMonth(prev, 1));
							}}
							className="inline-flex h-7 items-center bg-(--surface-panel-base) px-2 text-(--text-primary) hover:bg-(--surface-hover)"
						>
							<DittoIcon name="caret-right" size={13} />
						</button>
					</div>
					<Button
						type="button"
						size="xs"
						variant="default"
						data-testid="calendar-open-personal-drawer"
						disabled={isHistorical}
						onClick={() => {
							resetForm();
							setFormDate(activeSelectedDate);
							setDrawerOpen(true);
						}}
					>
						<DittoIcon name="plus" size={13} />
						新增个人事件
					</Button>
				</div>
			</header>
			{isHistorical && (
				<div className="border-t border-(--border-subtle) px-4 py-1.5">
					<HistoricalIndependentBanner isHistorical={isHistorical} asOfDate={clockAsOfDate} />
				</div>
			)}
			{feedback && (
				<div
					role={feedback.kind === "error" ? "alert" : "status"}
					data-testid="calendar-feedback"
					className={`border-t px-4 py-1.5 text-xs ${
						feedback.kind === "error"
							? "border-(--status-danger-fg) bg-(--status-danger-bg) text-(--status-danger-fg)"
							: "border-(--border-subtle) bg-(--surface-strip) text-(--text-primary)"
					}`}
				>
					{feedback.text}
				</div>
			)}
		</div>
	);

	const leftPane = (
		<section
			aria-label="月历事件视图"
			data-info-level="l1"
			data-info-unit="calendar-month-grid"
			className="flex min-h-0 flex-1 flex-col p-(--density-panel-padding)"
		>
			<div className="grid grid-cols-7 border-b border-(--border-subtle) pb-1.5 text-center text-sm font-medium text-(--text-tertiary)">
				{WEEKDAY_HEADERS.map((wd) => (
					<div key={wd}>周{wd}</div>
				))}
			</div>
			<div className="mt-1.5 grid flex-1 auto-rows-[minmax(min-content,1fr)] grid-cols-7 gap-1">
				{gridCells.map((cell) => {
					if (!cell.iso || cell.dayNum === null) {
						return <div key={cell.key} className="min-h-24 bg-(--surface-canvas)/40" />;
					}
					const dayEvents = eventsByDate.get(cell.iso) ?? [];
					const hasAlert = dayEvents.some((ev) => ev.holding_alert_active);
					const selected = activeSelectedDate === cell.iso;
					const isToday = cell.iso === todayIso;
					return (
						<button
							key={cell.key}
							type="button"
							data-testid={`calendar-grid-day-${cell.iso}`}
							aria-pressed={selected}
							aria-current={isToday ? "date" : undefined}
							onClick={() => setSelectedDate(cell.iso)}
							className={`flex min-h-24 flex-col items-start justify-between border p-1.5 text-left transition-colors focus-visible:outline-2 focus-visible:outline-(--border-focus) ${
								selected
									? "border-(--brand-accent) bg-(--interaction-selected-bg)"
									: hasAlert
										? "border-(--border-warning) bg-(--status-warn-bg)/60 hover:bg-(--surface-hover)"
										: isToday
											? "border-(--brand-accent) bg-(--surface-canvas) hover:bg-(--surface-hover)"
											: "border-(--border-subtle) bg-(--surface-panel-base) hover:bg-(--surface-hover)"
							}`}
						>
							<span className="flex w-full items-center justify-between gap-1">
								<span className="font-data text-sm font-medium text-(--text-primary)">{cell.dayNum}</span>
								<span className="min-w-[4ch] text-right font-tabular text-xs text-(--text-tertiary)">
									{verified ? dayEvents.length || "" : dayEvents.length ? `≥${dayEvents.length}` : "—"}
								</span>
								{isToday && (
									<span className="rounded-(--radius-2) bg-(--brand-accent-subtle) px-1 text-xs font-semibold text-(--brand-accent-stamp-fg)">
										今天
									</span>
								)}
							</span>
							{dayEvents.length > 0 && (
								<div className="w-full space-y-0.5">
									{overlappingHoldings(dayEvents) > 0 && (
										<span className="font-semibold text-(--status-warn-fg)">持仓冲突待核</span>
									)}
									{dayEvents.slice(0, 2).map((ev) => {
										const keyword = calendarCellKeyword(ev);
										const isCorporate = ev.instrument_name && ev.instrument_name !== keyword;
										const cellLabel = isCorporate ? `${keyword} · ${ev.instrument_name}` : keyword;
										return (
											<div
												key={ev.event_id}
												title={ev.title}
												className={`truncate rounded-(--radius-2) px-1 text-xs ${
													ev.holding_alert_active
														? "bg-(--status-warn-bg) font-medium text-(--status-warn-fg)"
														: ev.holding_alert_status === "exited"
															? "bg-(--surface-muted) text-(--text-tertiary)"
															: "bg-(--brand-accent-subtle) text-(--brand-accent-stamp-fg)"
												}`}
											>
												{ev.holding_alert_active ? "持仓 " : ""}
												{cellLabel}
											</div>
										);
									})}
									{dayEvents.length > 2 && (
										<div className="font-data text-xs text-(--text-tertiary)">+{dayEvents.length - 2}</div>
									)}
								</div>
							)}
						</button>
					);
				})}
			</div>
		</section>
	);

	const calendarStatus = (
		<>
			{gaps.length > 0 && (
				<CalendarCoverage
					key={JSON.stringify([calendarParams, liveBoundaryKey])}
					gaps={gaps}
					params={calendarParams}
					boundary={liveBoundaryKey}
				/>
			)}
			{calendarQuery.isFetching && snapshot && (
				<p role="status" className="px-4 text-sm text-(--text-secondary)">
					正在刷新，暂示上次读取的日历。
				</p>
			)}
		</>
	);

	const rightPane = (
		<div className="grid min-h-0 flex-1 grid-rows-2 divide-y divide-(--border-subtle) wrap-anywhere text-sm">
			{/* Selected Day Detail */}
			<section
				aria-label="选中日期持仓与退出进度详情"
				data-testid="calendar-selected-day-detail"
				data-scroll-pane="calendar-day"
				className="space-y-2.5 overflow-y-auto p-(--density-panel-padding)"
			>
				<div className="flex items-center justify-between">
					<h2 className="text-sm font-semibold text-(--text-primary)">{activeSelectedDate} 联动明细</h2>
					<span className="font-tabular text-(--text-tertiary)">{countLabel(selectedDayEvents.length)}</span>
				</div>
				{overlaps > 0 && (
					<p className="text-(--status-warn-fg)">同一持仓 {overlaps} 项 · 请核对同日事件与原计划是否冲突</p>
				)}
				{dayPage.pager}
				{!verified && !selectedDayEvents.length ? (
					<p className="text-(--text-tertiary)">{calendarQuery.isPending ? "正在读取当日事件…" : "当日事件待核"}</p>
				) : selectedDayEvents.length === 0 ? (
					<p className="text-(--text-tertiary)">该日期无记录事件。可选择其他日期或新增个人事件。</p>
				) : (
					<div className="divide-y divide-(--border-subtle)">
						{dayPage.items.map((ev, offset) => {
							const progress = ev.plan_progress;
							return (
								<article key={ev.event_id} className="space-y-1.5 py-2 first:pt-0 last:pb-0">
									<div className="flex flex-wrap items-center justify-between gap-2">
										<div className="font-medium text-(--text-primary)">
											<button
												type="button"
												className="mr-1 font-tabular text-(--text-link) aria-current:underline"
												{...dayPage.jumpButton(ev, offset)}
											>
												#{dayPage.start + offset + 1}
											</button>
											{ev.title}
											{ev.ticker && <span className="ml-1.5 font-data text-(--text-tertiary)">{ev.ticker}</span>}
										</div>
										{ev.instrument_id && (
											<Link
												to="/instruments/$id"
												params={{ id: String(ev.instrument_id) }}
												data-trail-selection-key={ev.event_id}
												ref={(node: HTMLAnchorElement | null) => {
													if (node && focusOnReturn.current === ev.event_id) {
														focusOnReturn.current = undefined;
														node.focus();
													}
												}}
												onClick={() =>
													useNavigationTrailStore.getState().pushFrame({
														route: "/markets/calendar",
														search: { month: monthIso, ...(accountId ? { account_id: accountId } : {}) },
														label: "事件日历",
														selectionKey: ev.event_id,
														groupKey: `${category}|${holdingsOnly ? "holdings" : "all"}`,
														destination: `/instruments/${ev.instrument_id}`,
														focusSelector: `[data-trail-selection-key="${ev.event_id}"]`,
													})
												}
												className="text-(--text-link) underline underline-offset-2 hover:text-(--text-link-hover)"
											>
												查看标的 K 线
											</Link>
										)}
									</div>
									<p className="text-(--text-secondary)">{ev.summary}</p>
									{ev.disclosure_status === "unresolved" && <p className="text-(--status-warn-fg)">披露关系待核</p>}
									{ev.disclosure_status === "revision" && <p className="text-(--text-secondary)">更正披露</p>}
									{ev.disclosure_status === "superseded" && <p className="text-(--text-tertiary)">原披露已更正</p>}
									{ev.holding_alert_status === "unknown" && <p className="text-(--status-warn-fg)">持仓与警示待核</p>}
									{snapshot && ev.has_full_summary && isCorporateCategory(ev.category) && (
										<CalendarDisclosure
											key={`${ev.event_id}|${snapshot.lake_generation_id}|${snapshot.clock.as_of_date}|${snapshot.clock.phase}`}
											params={{
												...snapshot.clock,
												category: ev.category,
												event_id: ev.event_id,
												event_date: ev.event_date,
												lake_generation_id: snapshot.lake_generation_id,
											}}
											refresh={() => void calendarQuery.refetch()}
										/>
									)}
									{ev.holding_alert_status === "exited" && (
										<p className="text-(--text-tertiary)">该标的已清仓退出：事件保留备忘，持仓警示已解除。</p>
									)}
									{progress && (
										<div className="space-y-1 pt-1">
											<div className="flex items-center justify-between">
												<span className="text-(--text-secondary)">退出/执行进度</span>
												<span className="font-data font-medium text-(--brand-accent)">{progress.progress_label}</span>
											</div>
											<ShareConservationScale
												plannedShares={progress.planned_shares}
												bookedShares={progress.booked_shares}
												confirmedPendingShares={progress.confirmed_pending_shares}
												compact
											/>
										</div>
									)}
								</article>
							);
						})}
					</div>
				)}
			</section>

			{/* Upcoming Countdown List */}
			<section
				aria-label="即将到来事件倒计时清单"
				data-info-level="l1"
				data-info-unit="calendar-countdown-list"
				data-scroll-pane="calendar-month"
				className="overflow-y-auto"
			>
				<header className="flex items-center justify-between border-b border-(--border-subtle) px-3 py-2">
					<h2 className="text-sm font-semibold text-(--text-primary)">本月事件倒计时</h2>
					<span className="font-tabular">距 {calendarQuery.data?.clock.as_of_date ?? "基准日待核"} · 自然日</span>
					<span className="font-tabular text-(--text-tertiary)">
						{verified ? `共 ${events.length} 项` : countLabel(events.length)}
					</span>
				</header>

				{calendarQuery.isLoading ? (
					<p className="p-(--density-panel-padding) text-(--text-secondary)">正在聚合事件日历…</p>
				) : null}
				{calendarQuery.isError && (
					<div
						role="alert"
						className="flex flex-wrap items-center justify-between gap-2 p-(--density-panel-padding) text-(--status-danger-fg)"
					>
						<span>
							日历加载失败。{snapshot ? "暂示上次读取的日历。" : ""}
							{describeApiError(calendarQuery.error)}
						</span>
						<Button type="button" size="xs" variant="outline" onClick={() => void calendarQuery.refetch()}>
							重试
						</Button>
					</div>
				)}
				{events.length === 0 ? (
					verified && (
						<p className="p-(--density-panel-padding) text-(--text-tertiary)">当前月份及筛选条件下暂无事件。</p>
					)
				) : (
					<>
						{monthPage.pager}
						<ul className="divide-y divide-(--border-subtle)">
							{monthPage.items.map((ev, offset) => {
								const unlock = calendarUnlock(ev);
								const progress = ev.plan_progress;
								const isSelected = activeSelectedDate === ev.event_date;
								return (
									<li
										key={ev.event_id}
										data-testid={`calendar-event-${ev.event_id}`}
										data-holding-alert-active={String(ev.holding_alert_active)}
										data-event-editable={String(ev.editable)}
										className={`space-y-1 px-3 py-2 transition-colors ${
											isSelected ? "bg-(--interaction-selected-bg)" : "hover:bg-(--surface-hover)"
										}`}
									>
										<div className="flex flex-wrap items-center justify-between gap-1.5">
											<div className="flex flex-wrap items-center gap-1.5">
												<span className="rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-panel-base) px-1.5 py-0.5 font-data font-medium text-(--text-primary)">
													{ev.days_remaining === 0 && isHistorical ? "基准日" : countdownLabel(ev.days_remaining)}
												</span>
												<span className="rounded-(--radius-2) bg-(--surface-muted) px-1.5 py-0.5 text-(--text-secondary)">
													{CATEGORY_LABELS[ev.category] ?? ev.category}
												</span>
												{ev.holding_alert_active && (
													<span className="rounded-(--radius-2) bg-(--status-warn-bg) px-1.5 py-0.5 font-medium text-(--status-warn-fg)">
														持仓警示
													</span>
												)}
												{ev.holding_alert_status === "exited" && (
													<span className="rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-panel-base) px-1.5 py-0.5 text-(--text-tertiary)">
														已退出 · 警示已解除
													</span>
												)}
											</div>
											<button
												type="button"
												{...monthPage.jumpButton(ev, offset)}
												className="font-data text-(--text-tertiary) hover:text-(--text-primary)"
											>
												{ev.event_date}
											</button>
										</div>

										<div className="flex items-start justify-between gap-2">
											<div className="min-w-0">
												<p className="font-medium text-(--text-primary)">{ev.title}</p>
												<p className="text-(--text-secondary)">{ev.summary}</p>
											</div>
											{ev.editable && (
												<div className="flex shrink-0 items-center gap-1">
													<Button
														size="xs"
														variant="ghost"
														disabled={isHistorical}
														onClick={() => {
															setConfirmDeleteId(null);
															startEditing(ev);
														}}
													>
														编辑
													</Button>
													{confirmDeleteId === ev.event_id ? (
														<span className="inline-flex items-center gap-1">
															<Button
																size="xs"
																variant="destructive"
																data-testid={`calendar-event-delete-confirm-${ev.event_id}`}
																disabled={isHistorical || deleteEventMutation.isPending}
																onClick={() => deleteEventMutation.mutate(ev.event_id)}
															>
																确认删除
															</Button>
															<Button size="xs" variant="outline" onClick={() => setConfirmDeleteId(null)}>
																取消
															</Button>
														</span>
													) : (
														<Button
															size="xs"
															variant="ghost"
															disabled={isHistorical || deleteEventMutation.isPending}
															onClick={() => setConfirmDeleteId(ev.event_id)}
														>
															删除
														</Button>
													)}
												</div>
											)}
										</div>

										<div className="flex flex-wrap items-center gap-x-3 gap-y-1 font-data text-(--text-secondary)">
											{ev.category === "dividend" && ev.estimated_dividend_payout != null && (
												<span>
													预计派息 ¥
													{new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 }).format(
														Math.round(ev.estimated_dividend_payout),
													)}
													{ev.current_shares != null && ev.current_shares > 0
														? `（按当前 ${ev.current_shares} 股估算）`
														: ""}
												</span>
											)}
											{unlock && (
												<span>
													解禁 {unlock.shares} 股 · 解禁占比 {unlock.ratio} · {unlock.estimate}
													{ev.float_ratio == null && " · 占比待核，无法判断是否达到 5%"}
												</span>
											)}
											{progress && (
												<span
													data-testid={`calendar-plan-progress-${ev.instrument_id}`}
													className="rounded-(--radius-2) bg-(--brand-accent-subtle) px-1.5 py-0.5 font-medium text-(--brand-accent-stamp-fg)"
												>
													{progress.progress_label}
												</span>
											)}
										</div>
									</li>
								);
							})}
						</ul>
					</>
				)}
			</section>
		</div>
	);

	return (
		<div data-testid="markets-calendar-page" className="h-full min-h-0 w-full">
			<WorkspaceSplitLayout
				header={headerNode}
				left={leftPane}
				right={
					<>
						{calendarStatus}
						{rightPane}
					</>
				}
				splitColumns="minmax(0, 62fr) minmax(0, 38fr)"
				leftHint="点击月历日期查看联动明细"
				rightHint="选中事件可跳转标的 K 线或编辑个人备忘"
			/>
			<CalendarPersonalEventDrawer
				open={drawerOpen}
				onOpenChange={setDrawerOpen}
				editingEventId={editingEventId}
				isHistorical={isHistorical}
				isPending={saveEventMutation.isPending}
				formDate={formDate}
				onFormDateChange={setFormDate}
				formCategory={formCategory}
				onFormCategoryChange={setFormCategory}
				formTitle={formTitle}
				onFormTitleChange={setFormTitle}
				formInstrument={formInstrument}
				onFormInstrumentChange={setFormInstrument}
				formNotes={formNotes}
				onFormNotesChange={setFormNotes}
				onCancelEdit={resetForm}
				onSubmit={() => saveEventMutation.mutate()}
			/>
		</div>
	);
}
