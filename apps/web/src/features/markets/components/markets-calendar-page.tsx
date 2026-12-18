import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useMemo, useState } from "react";
import { formatPlanProgressShort } from "@/api/signal-plans";
import { InstrumentAutocomplete, type InstrumentAutocompleteOption, ShareConservationScale } from "@/components/data";
import { HistoricalIndependentBanner } from "@/components/domain";
import { Button } from "@/components/ui/button";
import { useNavigationTrailStore } from "@/features/navigation";
import { toQueryClockParams, useQueryClockStore } from "@/features/shell";
import { useInstrumentSearchOptions } from "@/hooks/use-instrument-search";
import { useSignalPlansProgress } from "@/hooks/use-signal-plans-progress";
import { shanghaiTodayIso } from "@/lib/format-market";
import { instrumentFallbackLabels } from "@/lib/instrument-label";
import {
	type CalendarEventItemResponse,
	createCalendarCustomEvent,
	deleteCalendarCustomEvent,
	fetchMarketsCalendar,
	marketsCalendarKeys,
	updateCalendarCustomEvent,
} from "../api/calendar";

export interface MarketsCalendarPageProps {
	readonly initialMonth?: string | undefined;
	readonly accountId?: string | undefined;
}

type CategoryFilter = "all" | "macro" | "dividend" | "unlock" | "earnings" | "personal";

const CATEGORY_TABS: readonly { readonly id: CategoryFilter; readonly label: string }[] = [
	{ id: "all", label: "全部" },
	{ id: "macro", label: "宏观" },
	{ id: "dividend", label: "分红" },
	{ id: "unlock", label: "解禁" },
	{ id: "earnings", label: "业绩" },
	{ id: "personal", label: "个人备忘" },
];

// Keys are the categories the backend emits; an unmapped one would surface as a bare enum.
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

const WEEKDAY_HEADERS = ["一", "二", "三", "四", "五", "六", "日"] as const;

const INPUT_CLASS =
	"rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2.5 py-1.5 font-data text-xs text-(--text-primary) focus-visible:outline-2 focus-visible:outline-(--border-focus)";

function parseMonth(monthIso: string): { readonly year: number; readonly month: number } {
	const match = /^(\d{4})-(\d{2})$/.exec(monthIso);
	if (!match) {
		const today = shanghaiTodayIso();
		return { year: Number(today.slice(0, 4)), month: Number(today.slice(5, 7)) };
	}
	return { year: Number(match[1]), month: Number(match[2]) };
}

function formatMonthIso(year: number, month: number): string {
	return `${year}-${String(month).padStart(2, "0")}`;
}

function shiftMonth(monthIso: string, delta: number): string {
	const { year, month } = parseMonth(monthIso);
	const d = new Date(Date.UTC(year, month - 1 + delta, 1));
	return formatMonthIso(d.getUTCFullYear(), d.getUTCMonth() + 1);
}

function monthBounds(monthIso: string): {
	readonly startDate: string;
	readonly endDate: string;
	readonly daysInMonth: number;
	readonly firstWeekdayMon0: number;
} {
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

function formatCnyCompact(value: number): string {
	if (Math.abs(value) >= 1e8) return `¥${(value / 1e8).toFixed(2)}亿`;
	if (Math.abs(value) >= 1e4) return `¥${(value / 1e4).toFixed(2)}万`;
	return `¥${new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 }).format(Math.round(value))}`;
}

function countdownLabel(daysRemaining: number): string {
	if (daysRemaining === 0) return "今天";
	if (daysRemaining > 0) return `T-${daysRemaining} 天`;
	return `${Math.abs(daysRemaining)} 天前`;
}

/**
 * 17th Authoritative Production Route: `/markets/calendar` (V15 §03 / Q12).
 * Three-source unified calendar (Data Lake corporate events + deterministic annual macro schedule + SQLite personal events)
 * synced live with holding alerts and multi-fill execution plan progress.
 */
export function MarketsCalendarPage({ initialMonth, accountId }: MarketsCalendarPageProps = {}) {
	const queryClient = useQueryClient();
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const clockPhase = useQueryClockStore((s) => s.phase);
	const clockLiveDate = useQueryClockStore((s) => s.liveDate);
	const clockLivePhase = useQueryClockStore((s) => s.livePhase);
	const isHistorical = clockMode === "historical";
	// Live mode sends no clock: the server's live clock is the anchor, so a stale
	// or unknown client boundary can never decide which day is "today".
	const snapshotClock = toQueryClockParams({ mode: clockMode, asOfDate: clockAsOfDate, phase: clockPhase });

	const anchorDate = (isHistorical && clockAsOfDate) || shanghaiTodayIso();
	const [monthIso, setMonthIso] = useState<string>(() => initialMonth ?? anchorDate.slice(0, 7));
	const [category, setCategory] = useState<CategoryFilter>("all");
	const [holdingsOnly, setHoldingsOnly] = useState(false);
	const [selectedDate, setSelectedDate] = useState<string | null>(null);
	const [editingEventId, setEditingEventId] = useState<string | null>(null);
	const [formDate, setFormDate] = useState<string>(() => `${initialMonth ?? anchorDate.slice(0, 7)}-15`);
	const [formTitle, setFormTitle] = useState("");
	const [formCategory, setFormCategory] = useState("personal");
	const [formInstrument, setFormInstrument] = useState<InstrumentAutocompleteOption | null>(null);
	const [formNotes, setFormNotes] = useState("");
	const instrumentSearch = useInstrumentSearchOptions(formInstrument ? [formInstrument] : []);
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

	// Live mode sends no clock, so the key carries the store's live boundary instead: when the
	// health poll moves it (midnight, the close) "today" is recomputed, not served from cache.
	const liveBoundaryKey = snapshotClock || !clockLiveDate ? null : `${clockLiveDate}|${clockLivePhase}`;
	const calendarQuery = useQuery({
		queryKey: [...marketsCalendarKeys.range(calendarParams), liveBoundaryKey],
		queryFn: () => fetchMarketsCalendar(calendarParams),
	});
	// The server's anchor is the single "today" of this page, echoed back from the response.
	const todayIso = isHistorical ? null : (calendarQuery.data?.clock.as_of_date ?? null);

	// Live 7-view sync with signal execution plans cache
	const plansProgress = useSignalPlansProgress({
		accountId,
		enabled: true,
	});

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
				text: editingEventId ? `已更新个人事件「${saved.title}」` : `已添加个人事件「${saved.title}」至本地 SQLite`,
			});
			setEditingEventId(null);
			setFormTitle("");
			setFormInstrument(null);
			setFormNotes("");
			void queryClient.invalidateQueries({ queryKey: marketsCalendarKeys.all });
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: `保存事件失败：${err instanceof Error ? err.message : String(err)}` });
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
			setFeedback({ kind: "error", text: `删除失败：${err instanceof Error ? err.message : String(err)}` });
		},
	});

	const events = useMemo(() => {
		const raw = calendarQuery.data?.events ?? [];
		return [...raw].sort((a, b) => a.days_remaining - b.days_remaining || a.event_date.localeCompare(b.event_date));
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

	const activeSelectedDate = selectedDate ?? events[0]?.event_date ?? bounds.startDate;
	const selectedDayEvents = eventsByDate.get(activeSelectedDate) ?? [];

	const resolveLiveProgress = (ev: CalendarEventItemResponse) => {
		const livePlan = ev.instrument_id ? plansProgress.byInstrumentId.get(ev.instrument_id) : undefined;
		if (livePlan) {
			return {
				label: formatPlanProgressShort(livePlan.progress),
				plannedShares: livePlan.progress.planned_shares,
				bookedShares: livePlan.progress.booked_shares,
				confirmedPendingShares: livePlan.progress.confirmed_pending_shares,
			};
		}
		if (ev.plan_progress) {
			return {
				label: ev.plan_progress.progress_label,
				plannedShares: ev.plan_progress.planned_shares,
				bookedShares: ev.plan_progress.booked_shares,
				confirmedPendingShares: ev.plan_progress.confirmed_pending_shares,
			};
		}
		return null;
	};

	const startEditing = (ev: CalendarEventItemResponse) => {
		setEditingEventId(ev.event_id);
		setFormDate(ev.event_date);
		setFormTitle(ev.title);
		setFormCategory(ev.category || "personal");
		const labels = ev.instrument_id ? instrumentFallbackLabels(ev.instrument_id, ev.ts_code) : null;
		setFormInstrument(
			ev.instrument_id && labels
				? {
						instrumentId: ev.instrument_id,
						tsCode: labels.tsCode,
						name: ev.instrument_name ?? labels.name,
					}
				: null,
		);
		setFormNotes(ev.notes ?? "");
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

	return (
		<div data-testid="markets-calendar-page" className="grid gap-(--density-gutter) p-(--density-panel-padding)">
			<header
				data-info-level="l1"
				data-info-unit="markets-calendar-header"
				className="flex flex-wrap items-center justify-between gap-3 border-b border-(--border-subtle) pb-3"
			>
				<div>
					<div className="flex flex-wrap items-center gap-2">
						<h1 className="text-lg font-semibold text-(--text-primary)">事件日历 · 宏观 / 持仓个股 / 个人备忘</h1>
						{isHistorical && (
							<span
								data-testid="calendar-historical-notice"
								className="rounded-(--radius-3) border border-(--border-warning) bg-(--status-warn-bg) px-2 py-0.5 text-xs font-medium text-(--status-warn-fg)"
							>
								独立时段 · 账本与计划只读（as_of {clockAsOfDate}）
							</span>
						)}
					</div>
					<p className="mt-0.5 text-xs text-(--text-secondary)">
						三源合一聚合（黄金湖分红/解禁/业绩 + 年度宏观日程 + SQLite 个人事件），实时同步持仓与分批退出进度。
					</p>
				</div>

				<div className="flex flex-wrap items-center gap-2 text-xs">
					<span className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2.5 py-1 font-data tabular-nums text-(--text-primary)">
						持仓警示 {calendarQuery.data?.active_holding_alert_count ?? 0}
					</span>
					<span className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2.5 py-1 font-data tabular-nums text-(--text-secondary)">
						已退出保留 {calendarQuery.data?.exited_holding_event_count ?? 0}
					</span>
					<div className="inline-flex items-center overflow-hidden rounded-(--radius-3) border border-(--border-default)">
						<button
							type="button"
							aria-label="上一月"
							onClick={() => setMonthIso((prev) => shiftMonth(prev, -1))}
							className="bg-(--surface-panel-base) px-2.5 py-1 text-xs text-(--text-primary) hover:bg-(--surface-hover)"
						>
							←
						</button>
						<span className="bg-(--surface-canvas) px-3 py-1 font-data font-medium text-(--text-primary)">
							{monthIso}
						</span>
						<button
							type="button"
							aria-label="下一月"
							onClick={() => setMonthIso((prev) => shiftMonth(prev, 1))}
							className="bg-(--surface-panel-base) px-2.5 py-1 text-xs text-(--text-primary) hover:bg-(--surface-hover)"
						>
							→
						</button>
					</div>
				</div>
			</header>

			<HistoricalIndependentBanner isHistorical={isHistorical} asOfDate={clockAsOfDate} />

			{/* Filter bar */}
			<div className="flex flex-wrap items-center justify-between gap-2 text-xs">
				<fieldset className="m-0 flex flex-wrap items-center gap-1.5 border-0 p-0" aria-label="事件类别筛选">
					{CATEGORY_TABS.map((tab) => {
						const active = category === tab.id;
						return (
							<button
								key={tab.id}
								type="button"
								aria-pressed={active}
								onClick={() => setCategory(tab.id)}
								className={`rounded-(--radius-3) border px-2.5 py-1 text-xs transition-colors ${
									active
										? "border-(--brand-accent) bg-(--interaction-selected-bg) font-medium text-(--text-primary)"
										: "border-(--border-subtle) bg-(--surface-panel-base) text-(--text-secondary) hover:bg-(--surface-hover)"
								}`}
							>
								{tab.label}
							</button>
						);
					})}
				</fieldset>
				<label className="inline-flex items-center gap-1.5 text-(--text-secondary)">
					<input type="checkbox" checked={holdingsOnly} onChange={(e) => setHoldingsOnly(e.currentTarget.checked)} />
					仅看持仓关联事件
				</label>
			</div>

			{feedback && (
				<div
					role={feedback.kind === "error" ? "alert" : "status"}
					data-testid="calendar-feedback"
					className={`rounded-(--radius-3) border px-3 py-2 text-xs ${
						feedback.kind === "error"
							? "border-(--status-danger-fg) bg-(--status-danger-bg) text-(--status-danger-fg)"
							: "border-(--border-subtle) bg-(--surface-strip) text-(--text-primary)"
					}`}
				>
					{feedback.text}
				</div>
			)}

			<div className="grid gap-(--density-gutter) xl:grid-cols-[minmax(340px,0.95fr)_minmax(0,1.25fr)]">
				{/* Left Pane: Countdown list + Personal Event CRUD form */}
				<div className="space-y-4">
					<section
						aria-label="即将到来事件倒计时清单"
						data-info-level="l1"
						data-info-unit="calendar-countdown-list"
						className="rounded-(--radius-4) border border-(--border-subtle) bg-(--surface-panel-base)"
					>
						<header className="flex items-center justify-between border-b border-(--border-subtle) px-3 py-2.5">
							<h2 className="text-sm font-semibold text-(--text-primary)">近期事件倒计时</h2>
							<span className="font-data text-xs text-(--text-tertiary)">共 {events.length} 项</span>
						</header>

						{calendarQuery.isLoading ? (
							<p className="p-4 text-xs text-(--text-secondary)">正在聚合事件日历…</p>
						) : calendarQuery.isError ? (
							<div
								role="alert"
								className="flex flex-wrap items-center justify-between gap-2 p-4 text-xs text-(--status-danger-fg)"
							>
								<span>日历加载失败：{String(calendarQuery.error)}</span>
								<Button type="button" size="xs" variant="outline" onClick={() => void calendarQuery.refetch()}>
									重试
								</Button>
							</div>
						) : events.length === 0 ? (
							<p className="p-4 text-xs text-(--text-tertiary)">当前月份及筛选条件下暂无事件。</p>
						) : (
							<ul className="divide-y divide-(--border-subtle)">
								{events.map((ev) => {
									const progress = resolveLiveProgress(ev);
									const isSelected = activeSelectedDate === ev.event_date;
									return (
										<li
											key={ev.event_id}
											data-testid={`calendar-event-${ev.event_id}`}
											data-holding-alert-active={String(ev.holding_alert_active)}
											data-event-editable={String(ev.editable)}
											className={`space-y-1.5 px-3 py-2.5 text-xs transition-colors ${
												isSelected ? "bg-(--interaction-selected-bg)" : "hover:bg-(--surface-hover)"
											}`}
										>
											<div className="flex flex-wrap items-center justify-between gap-2">
												<div className="flex flex-wrap items-center gap-1.5">
													<span className="rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-canvas) px-1.5 py-0.5 font-data font-medium text-(--text-primary)">
														{countdownLabel(ev.days_remaining)}
													</span>
													<span className="rounded-(--radius-2) bg-(--surface-muted) px-1.5 py-0.5 text-(--text-secondary)">
														{CATEGORY_LABELS[ev.category] ?? ev.category}
													</span>
													{ev.holding_alert_active && (
														<span className="rounded-(--radius-2) bg-(--status-warn-bg) px-1.5 py-0.5 font-medium text-(--status-warn-fg)">
															▲ 持仓警示
														</span>
													)}
													{ev.holding_alert_status === "exited" && (
														<span className="rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-canvas) px-1.5 py-0.5 text-(--text-tertiary)">
															已退出 · 警示已解除
														</span>
													)}
												</div>
												<button
													type="button"
													onClick={() => setSelectedDate(ev.event_date)}
													className="font-data text-(--text-tertiary) hover:text-(--text-primary)"
												>
													{ev.event_date}
												</button>
											</div>

											<div className="flex items-start justify-between gap-2">
												<div className="min-w-0">
													<p className="font-medium text-(--text-primary)">{ev.title}</p>
													<p className="mt-0.5 text-(--text-secondary)">{ev.summary}</p>
												</div>
												{ev.editable && (
													<div className="flex shrink-0 items-center gap-1">
														<Button
															size="sm"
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
																	size="sm"
																	variant="destructive"
																	data-testid={`calendar-event-delete-confirm-${ev.event_id}`}
																	disabled={isHistorical || deleteEventMutation.isPending}
																	onClick={() => deleteEventMutation.mutate(ev.event_id)}
																>
																	确认删除
																</Button>
																<Button size="sm" variant="outline" onClick={() => setConfirmDeleteId(null)}>
																	取消
																</Button>
															</span>
														) : (
															<Button
																size="sm"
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

											{/* Dividend payout / Unlock impact / Live synced plan progress */}
											<div className="flex flex-wrap items-center gap-x-3 gap-y-1 font-data text-xs text-(--text-secondary)">
												{ev.category === "dividend" &&
													ev.estimated_dividend_payout !== null &&
													ev.estimated_dividend_payout !== undefined && (
														<span>
															预计派息 ¥
															{new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 }).format(
																Math.round(ev.estimated_dividend_payout),
															)}
															{ev.current_shares > 0 ? `（按当前 ${ev.current_shares} 股估算）` : ""}
														</span>
													)}
												{(ev.category === "share_unlock" || ev.category === "unlock") &&
													ev.float_ratio !== null &&
													ev.float_ratio !== undefined && (
														<span>
															解禁占比 {(ev.float_ratio * 100).toFixed(2)}%
															{ev.estimated_unlock_value_cny
																? ` · 约 ${formatCnyCompact(ev.estimated_unlock_value_cny)}`
																: ""}
														</span>
													)}
												{progress && (
													<span
														data-testid={`calendar-plan-progress-${ev.instrument_id}`}
														className="rounded-(--radius-2) bg-(--brand-accent-subtle) px-1.5 py-0.5 font-medium text-(--brand-accent-stamp-fg)"
													>
														{progress.label}
													</span>
												)}
											</div>
										</li>
									);
								})}
							</ul>
						)}
					</section>

					{/* Personal Event Add / Edit Form (SQLite persisted) */}
					<section
						aria-label="个人自定义日历事件"
						data-info-level="l2"
						data-info-unit="calendar-personal-form"
						className="rounded-(--radius-4) border border-(--border-subtle) bg-(--surface-panel-base) p-3 text-xs space-y-2.5"
					>
						<h2 className="text-sm font-semibold text-(--text-primary)">
							{editingEventId ? "编辑个人备忘事件" : "添加个人备忘事件（保存在本机）"}
						</h2>
						<div className="grid gap-2 sm:grid-cols-2">
							<label className="grid gap-1 text-(--text-secondary)">
								日期
								<input
									aria-label="个人事件日期"
									type="date"
									value={formDate}
									onChange={(e) => setFormDate(e.currentTarget.value)}
									className={INPUT_CLASS}
								/>
							</label>
							<label className="grid gap-1 text-(--text-secondary)">
								分类
								<select
									aria-label="个人事件分类"
									value={formCategory}
									onChange={(e) => setFormCategory(e.currentTarget.value)}
									className={INPUT_CLASS}
								>
									<option value="personal">个人备忘</option>
									<option value="research">调研纪要</option>
									<option value="rebalance">调仓复查</option>
								</select>
							</label>
						</div>
						<div className="grid gap-2 sm:grid-cols-2">
							<label className="grid gap-1 text-(--text-secondary)">
								标题
								<input
									aria-label="事件标题"
									type="text"
									placeholder="如：半导体产业链纪要复核"
									value={formTitle}
									onChange={(e) => setFormTitle(e.currentTarget.value)}
									className={INPUT_CLASS}
								/>
							</label>
							<InstrumentAutocomplete
								label="关联标的（选填，代码/名称/拼音）"
								placeholder="搜索 600519 / 茅台 / gzmt"
								options={instrumentSearch.options}
								value={formInstrument}
								isLoading={instrumentSearch.isLoading}
								onQueryChange={instrumentSearch.setQuery}
								onSelect={setFormInstrument}
								testId="calendar-instrument-autocomplete"
							/>
						</div>
						<label className="grid gap-1 text-(--text-secondary)">
							备注
							<textarea
								aria-label="事件备注"
								rows={2}
								placeholder="记录检查点、持仓计划或触发条件…"
								value={formNotes}
								onChange={(e) => setFormNotes(e.currentTarget.value)}
								className={`${INPUT_CLASS} resize-y font-sans`}
							/>
						</label>
						<div className="flex items-center justify-end gap-2">
							{editingEventId && (
								<Button
									type="button"
									size="sm"
									variant="secondary"
									onClick={() => {
										setEditingEventId(null);
										setFormTitle("");
										setFormNotes("");
									}}
								>
									取消编辑
								</Button>
							)}
							<Button
								type="button"
								size="sm"
								variant="default"
								data-testid="calendar-personal-submit"
								disabled={isHistorical || saveEventMutation.isPending || !formTitle.trim()}
								onClick={() => saveEventMutation.mutate()}
							>
								{saveEventMutation.isPending ? "保存中…" : editingEventId ? "保存修改" : "添加个人事件"}
							</Button>
						</div>
					</section>
				</div>

				{/* Right Pane: Interactive Month Calendar Grid + Live Holding/Exit Progress Detail */}
				<div className="space-y-4">
					<section
						aria-label="月历事件视图"
						data-info-level="l1"
						data-info-unit="calendar-month-grid"
						className="rounded-(--radius-4) border border-(--border-subtle) bg-(--surface-panel-base) p-3"
					>
						<div className="grid grid-cols-7 gap-1 border-b border-(--border-subtle) pb-1.5 text-center text-xs font-medium text-(--text-tertiary)">
							{WEEKDAY_HEADERS.map((wd) => (
								<div key={wd}>周{wd}</div>
							))}
						</div>
						<div className="mt-1.5 grid grid-cols-7 gap-1">
							{gridCells.map((cell) => {
								if (!cell.iso || cell.dayNum === null) {
									return <div key={cell.key} className="min-h-16 rounded-(--radius-3) bg-(--surface-canvas)/40" />;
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
										className={`flex min-h-16 flex-col items-start justify-between rounded-(--radius-3) border p-1.5 text-left transition-colors focus-visible:outline-2 focus-visible:outline-(--border-focus) ${
											selected
												? "border-(--brand-accent) bg-(--interaction-selected-bg)"
												: hasAlert
													? "border-(--border-warning) bg-(--status-warn-bg)/60 hover:bg-(--surface-hover)"
													: isToday
														? "border-(--brand-accent) bg-(--surface-canvas) hover:bg-(--surface-hover)"
														: "border-(--border-subtle) bg-(--surface-canvas) hover:bg-(--surface-hover)"
										}`}
									>
										<span className="flex w-full items-center justify-between gap-1">
											<span className="font-data text-xs font-medium text-(--text-primary)">{cell.dayNum}</span>
											{isToday && (
												<span className="rounded-(--radius-2) bg-(--brand-accent-subtle) px-1 text-xs font-semibold text-(--brand-accent-stamp-fg)">
													今天
												</span>
											)}
										</span>
										{dayEvents.length > 0 && (
											<div className="w-full space-y-0.5">
												{dayEvents.slice(0, 2).map((ev) => (
													<div
														key={ev.event_id}
														className={`truncate rounded-(--radius-2) px-1 text-xs ${
															ev.holding_alert_active
																? "bg-(--status-warn-bg) font-medium text-(--status-warn-fg)"
																: ev.holding_alert_status === "exited"
																	? "bg-(--surface-muted) text-(--text-tertiary)"
																	: "bg-(--brand-accent-subtle) text-(--brand-accent-stamp-fg)"
														}`}
													>
														{ev.instrument_name ?? ev.title}
													</div>
												))}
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

					{/* Selected Day Holding & Exit Progress Detail */}
					<section
						aria-label="选中日期持仓与退出进度详情"
						data-testid="calendar-selected-day-detail"
						className="rounded-(--radius-4) border border-(--border-subtle) bg-(--surface-panel-base) p-3 text-xs space-y-3"
					>
						<div className="flex items-center justify-between border-b border-(--border-subtle) pb-2">
							<h2 className="text-sm font-semibold text-(--text-primary)">{activeSelectedDate} 事件与持仓联动明细</h2>
							<span className="font-data text-(--text-tertiary)">{selectedDayEvents.length} 项</span>
						</div>

						{selectedDayEvents.length === 0 ? (
							<p className="text-(--text-tertiary)">该日期无记录事件；可在左侧添加个人备忘或点击有标记的日期。</p>
						) : (
							<div className="space-y-3">
								{selectedDayEvents.map((ev) => {
									const progress = resolveLiveProgress(ev);
									return (
										<article
											key={ev.event_id}
											className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-2.5 space-y-2"
										>
											<div className="flex flex-wrap items-center justify-between gap-2">
												<div className="font-medium text-(--text-primary)">
													{ev.title}
													{ev.ts_code ? (
														<span className="ml-1.5 font-data text-(--text-tertiary)">{ev.ts_code}</span>
													) : null}
												</div>
												{ev.instrument_id && (
													<Link
														to="/instruments/$id"
														params={{ id: String(ev.instrument_id) }}
														data-trail-selection-key={ev.event_id}
														onClick={() =>
															useNavigationTrailStore.getState().pushFrame({
																route: "/markets/calendar",
																search: {
																	month: monthIso,
																	...(accountId ? { account_id: accountId } : {}),
																},
																label: "事件日历",
																selectionKey: ev.event_id,
																focusSelector: `[data-trail-selection-key="${ev.event_id}"]`,
															})
														}
														className="text-(--text-link) underline underline-offset-2 hover:text-(--text-link-hover)"
													>
														查看标的 K 线 →
													</Link>
												)}
											</div>
											<p className="text-(--text-secondary)">{ev.summary}</p>
											{ev.holding_alert_status === "exited" && (
												<p className="text-(--text-tertiary)">
													该标的当前已全部退出清仓：事件保留作研究备忘，持仓风险警示已自动解除。
												</p>
											)}
											{progress && (
												<div className="space-y-1 border-t border-(--border-subtle) pt-2">
													<div className="flex items-center justify-between">
														<span className="text-(--text-secondary)">分批退出 / 执行计划进度</span>
														<span className="font-data font-medium text-(--brand-accent)">{progress.label}</span>
													</div>
													<ShareConservationScale
														plannedShares={progress.plannedShares}
														bookedShares={progress.bookedShares}
														confirmedPendingShares={progress.confirmedPendingShares}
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
				</div>
			</div>
		</div>
	);
}
