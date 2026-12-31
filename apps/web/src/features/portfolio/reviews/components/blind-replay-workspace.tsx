import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { useBlindReplayCanvasStore } from "@/features/shell";
import { describeApiError } from "@/lib/api-error-text";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import {
	BLIND_REPLAY_ACTION_LABELS,
	BLIND_REPLAY_CALIBER_LABELS,
	type BlindReplayActionLiteral,
	type BlindReplayBarResponse,
	type BlindReplayCaliberLiteral,
	type BlindReplaySessionDetailResponse,
	blindReplayKeys,
	createBlindReplaySession,
	lockBlindReplaySession,
	retryBlindReplaySession,
	stepBlindReplaySession,
} from "../../api/blind-replay";

// The pause screen removes the editor. Restore its selection before the next
// keystroke can reach the global bar controls, but never on another step.
function useResumeNote(session: string | undefined, step: number | undefined) {
	const saved = useRef<{
		session: string;
		step: number;
		range: [number, number, "forward" | "backward" | "none"];
	} | null>(null);
	return useCallback(
		(node: HTMLTextAreaElement | null) => {
			if (!node || !session || step === undefined) return;
			const prior = saved.current;
			saved.current = null;
			if (
				prior?.session === session &&
				prior.step === step &&
				!node.disabled &&
				document.activeElement === document.body
			) {
				node.focus({ preventScroll: true });
				node.setSelectionRange(...prior.range);
			}
			return () => {
				if (document.activeElement === node) {
					saved.current = { session, step, range: [node.selectionStart, node.selectionEnd, node.selectionDirection] };
				}
			};
		},
		[session, step],
	);
}

export interface BlindReplayWorkspaceProps {
	readonly accountId: string;
	readonly tradeRef: string;
	readonly instrumentId: number;
	readonly instrumentLabel?: string | undefined;
	readonly entryDate: string;
	readonly cutoff: string;
	readonly paused: boolean;
	readonly onRetry?: (() => void) | undefined;
	readonly onExit: () => void;
}

interface StepDraftState {
	readonly action: BlindReplayActionLiteral;
	readonly note: string;
}

const DEFAULT_STEP_DRAFT: StepDraftState = { action: "hold", note: "" };
const DECISION_ACTIONS: readonly BlindReplayActionLiteral[] = ["hold", "trim_half", "exit_all"];
const SVG_W = 640;
const SVG_H = 240;
const PAD_X = 24;
const PAD_Y = 20;

function readStepDraft(
	step: number,
	localDrafts: Readonly<Record<string, StepDraftState>>,
	serverDrafts: Readonly<Record<string, Readonly<Record<string, unknown>>>>,
): StepDraftState {
	const key = String(step);
	const local = localDrafts[key];
	if (local) return local;
	const srv = serverDrafts[key];
	if (srv) {
		const rawAction = srv["action"];
		const action: BlindReplayActionLiteral =
			rawAction === "hold" || rawAction === "trim_half" || rawAction === "exit_all" ? rawAction : "hold";
		const note = typeof srv["note"] === "string" ? srv["note"] : "";
		return { action, note };
	}
	return DEFAULT_STEP_DRAFT;
}

function caliberBadgeStyle(caliber: BlindReplayCaliberLiteral): string {
	if (caliber === "first_observation") {
		return "border-(--brand-accent) bg-(--brand-accent-subtle) text-(--brand-accent)";
	}
	if (caliber === "rewind_review") {
		return "border-(--status-warn-fg)/50 bg-(--status-warn-bg) text-(--status-warn-fg)";
	}
	return "border-(--border-strong) bg-(--surface-canvas) text-(--text-secondary)";
}

/**
 * Full-Canvas Independent Anti-Peeking Blind Replay Studio (US 25):
 * - Lazily loaded to keep initial JS bundle well under 300 KiB gzip
 * - Activates full-canvas shell mode (zero QueryClock, zero global bell, zero future calendar)
 * - Strictly renders `bar_index <= current_step` before lock via `/step`
 * - Preserves independent per-step drafts & guarantees 0px radio coordinate stability on `[` rewind
 */
export function BlindReplayWorkspace({
	accountId,
	tradeRef,
	instrumentId,
	instrumentLabel,
	entryDate,
	cutoff,
	paused,
	onRetry,
	onExit,
}: BlindReplayWorkspaceProps) {
	const queryClient = useQueryClient();
	const setCanvasActive = useBlindReplayCanvasStore((s) => s.setActive);
	const [session, setSession] = useState<BlindReplaySessionDetailResponse | null>(null);
	const [localDrafts, setLocalDrafts] = useState<Record<string, StepDraftState>>({});
	const [errorMsg, setErrorMsg] = useState<string | null>(null);
	const initStartedRef = useRef(false);

	// Enter full-canvas isolation on mount and strictly restore global shell on unmount
	useEffect(() => {
		setCanvasActive(true);
		return () => {
			setCanvasActive(false);
		};
	}, [setCanvasActive]);

	// The server can return warm-up bars or daily data when minute coverage is missing.
	// A trade reference alone does not identify a replay window.
	function acceptSession(detail: BlindReplaySessionDetailResponse) {
		const view = detail.step_view;
		const entry = view.visible_bars.find((bar) => bar.bar_index === detail.entry_bar_index);
		function withinCutoff(bar: BlindReplayBarResponse) {
			const day = bar.timestamp.slice(0, 10);
			return isValidIsoCalendarDate(day) && day <= cutoff;
		}
		if (
			detail.account_id !== accountId ||
			detail.trade_ref !== tradeRef ||
			detail.instrument_id !== instrumentId ||
			(session && (detail.session_id !== session.session_id || detail.entry_bar_index !== session.entry_bar_index)) ||
			(!session && view.current_step !== detail.entry_bar_index) ||
			(view.current_step >= detail.entry_bar_index && entry?.timestamp.slice(0, 10) !== entryDate) ||
			!view.visible_bars.every(withinCutoff) ||
			!(view.revealed_outcome?.future_bars ?? []).every(withinCutoff)
		) {
			setSession(null);
			setErrorMsg("未核实原成交、入场日或行情截止，已停止盲测。请退出后重新选择。");
			return;
		}
		setSession(detail);
		setErrorMsg(null);
	}

	const createMutation = useMutation({
		mutationFn: () =>
			createBlindReplaySession({
				account_id: accountId,
				trade_ref: tradeRef,
				instrument_id: instrumentId,
				entry_bar_index: 0,
				start_date: entryDate,
				end_date: cutoff,
				as_of_date: cutoff,
			}),
		onSuccess: (detail) => {
			acceptSession(detail);
			void queryClient.invalidateQueries({ queryKey: blindReplayKeys.all });
		},
		onError: (err) => {
			setErrorMsg(describeApiError(err));
		},
	});

	useEffect(() => {
		if (paused || initStartedRef.current) return;
		initStartedRef.current = true;
		createMutation.mutate();
	}, [createMutation, paused]);

	const stepMutation = useMutation({
		mutationFn: ({
			sessionId,
			requestedStep,
			draftStepIndex,
			draft,
		}: {
			readonly sessionId: string;
			readonly requestedStep: number;
			readonly draftStepIndex: number;
			readonly draft: StepDraftState;
		}) =>
			stepBlindReplaySession(sessionId, {
				requested_step: requestedStep,
				draft_step_index: draftStepIndex,
				draft_action: draft.action,
				draft_note: draft.note,
			}),
		onSuccess: (detail) => {
			acceptSession(detail);
		},
		onError: (err) => {
			setErrorMsg(describeApiError(err));
		},
	});

	const lockMutation = useMutation({
		mutationFn: ({
			sessionId,
			decisionStep,
			draft,
		}: {
			readonly sessionId: string;
			readonly decisionStep: number;
			readonly draft: StepDraftState;
		}) =>
			lockBlindReplaySession(sessionId, {
				decision_step: decisionStep,
				action: draft.action,
				rationale: draft.note,
			}),
		onSuccess: (detail) => {
			acceptSession(detail);
			void queryClient.invalidateQueries({ queryKey: blindReplayKeys.all });
		},
		onError: (err) => {
			setErrorMsg(describeApiError(err));
		},
	});

	const retryMutation = useMutation({
		mutationFn: (sessionId: string) => retryBlindReplaySession(sessionId),
		onSuccess: (detail) => {
			setLocalDrafts({});
			acceptSession(detail);
		},
		onError: (err) => {
			setErrorMsg(describeApiError(err));
		},
	});

	const currentStep = session?.step_view.current_step ?? 0;
	const currentDraft = useMemo(
		() => readStepDraft(currentStep, localDrafts, session?.step_drafts ?? {}),
		[currentStep, localDrafts, session?.step_drafts],
	);

	const updateCurrentDraft = useCallback(
		(patch: Partial<StepDraftState>) => {
			const key = String(currentStep);
			setLocalDrafts((prev) => ({
				...prev,
				[key]: {
					...readStepDraft(currentStep, prev, session?.step_drafts ?? {}),
					...patch,
				},
			}));
		},
		[currentStep, session?.step_drafts],
	);

	const handleStepDelta = useCallback(
		(delta: -1 | 1) => {
			if (!session || session.step_view.is_locked || stepMutation.isPending || lockMutation.isPending) return;
			const nextStep = Math.max(0, Math.min(session.step_view.total_bars - 1, session.step_view.current_step + delta));
			if (nextStep === session.step_view.current_step) return;
			stepMutation.mutate({
				sessionId: session.session_id,
				requestedStep: nextStep,
				draftStepIndex: session.step_view.current_step,
				draft: currentDraft,
			});
		},
		[currentDraft, lockMutation.isPending, session, stepMutation],
	);

	// Global `[` / `]` bar stepping inside full-canvas blind replay (ignore while typing in inputs)
	useEffect(() => {
		if (paused) return;
		const onKeyDown = (event: KeyboardEvent) => {
			const target = event.target;
			if (target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement) return;
			if (event.key === "[") {
				event.preventDefault();
				event.stopPropagation();
				handleStepDelta(-1);
			} else if (event.key === "]") {
				event.preventDefault();
				event.stopPropagation();
				handleStepDelta(1);
			}
		};
		window.addEventListener("keydown", onKeyDown);
		return () => window.removeEventListener("keydown", onKeyDown);
	}, [handleStepDelta, paused]);

	const stepView = session?.step_view ?? null;
	const noteRef = useResumeNote(session?.session_id, stepView?.current_step);
	// Defense-in-depth anti-peeking filter on client: strictly never render bars > current_step before lock
	const safeVisibleBars: readonly BlindReplayBarResponse[] = useMemo(() => {
		if (!stepView) return [];
		return stepView.visible_bars.filter((b) => b.bar_index <= stepView.current_step);
	}, [stepView]);

	const revealedFutureBars: readonly BlindReplayBarResponse[] =
		stepView?.is_locked && stepView.revealed_outcome ? stepView.revealed_outcome.future_bars : [];

	const allRenderedBars = useMemo(
		() => [...safeVisibleBars, ...revealedFutureBars],
		[revealedFutureBars, safeVisibleBars],
	);

	const activeCaliber: BlindReplayCaliberLiteral =
		session?.step_view.is_locked && session.judgment_caliber
			? session.judgment_caliber
			: (session?.step_view.preview_caliber ?? "first_observation");

	const totalSlots = Math.max(stepView?.total_bars ?? 6, allRenderedBars.length, 1);
	const slotW = (SVG_W - PAD_X * 2) / totalSlots;
	const candleW = Math.min(24, Math.max(6, slotW * 0.54));

	const priceBounds = useMemo(() => {
		if (allRenderedBars.length === 0) return { lo: 90, hi: 100 };
		const lo = Math.min(...allRenderedBars.map((b) => b.low));
		const hi = Math.max(...allRenderedBars.map((b) => b.high));
		const pad = Math.max(0.05, (hi - lo) * 0.12);
		return { lo: lo - pad, hi: hi + pad };
	}, [allRenderedBars]);

	const toY = (price: number) =>
		PAD_Y + ((priceBounds.hi - price) / Math.max(0.001, priceBounds.hi - priceBounds.lo)) * (SVG_H - PAD_Y * 2);

	const futureMaskX = PAD_X + safeVisibleBars.length * slotW;
	const futureMaskW = Math.max(0, SVG_W - PAD_X - futureMaskX);

	if (paused) {
		return (
			<section className="flex min-h-screen flex-col items-center justify-center gap-3 bg-(--surface-canvas) text-sm text-(--text-primary)">
				<p role="alert">
					盲测已暂停。{onRetry ? "原成交核对失败，草稿仍保留。" : "等待业务时钟、原成交和行情截止日核对完成。"}
				</p>
				{onRetry && <Button onClick={onRetry}>重新核对原成交</Button>}
				<Button onClick={onExit}>退出盲测并放弃未提交的草稿</Button>
			</section>
		);
	}

	return (
		<section
			aria-label="全画布反偷看独立盲测训练营"
			data-testid="blind-replay-workspace"
			className="flex min-h-screen w-full flex-col bg-(--surface-canvas) text-(--text-primary)"
		>
			{/* Minimal distraction-free top bar (NO QueryClock, NO notification bell, NO future PnL) */}
			<header className="flex h-12 shrink-0 items-center justify-between gap-3 border-b border-(--border-subtle) bg-(--surface-panel-base) px-4">
				<div className="flex items-center gap-3">
					<span className="text-sm font-semibold text-(--text-primary)">独立盲测训练营 · 从成交日首柱逐柱推演</span>
					<span className="font-data text-xs text-(--text-secondary)">
						{instrumentLabel ?? `标的 #${instrumentId}`} · 成交 {tradeRef}
					</span>
				</div>
				<div className="flex items-center gap-2">
					{stepView && (
						<span className="font-data text-xs text-(--text-secondary) tabular-nums">
							当前柱 {stepView.current_step + 1} / {stepView.total_bars} · 已揭露最高水位 #
							{stepView.replay_seen_watermark + 1}
						</span>
					)}
					<Button
						type="button"
						size="xs"
						variant="outline"
						data-testid="blind-replay-exit-btn"
						onClick={() => {
							setCanvasActive(false);
							onExit();
						}}
					>
						退出盲测并返回复盘
					</Button>
				</div>
			</header>

			{errorMsg && (
				<div
					role="alert"
					className="mx-4 mt-3 rounded-(--radius-3) border border-(--status-danger-fg) bg-(--status-danger-bg) px-3 py-2 text-xs text-(--status-danger-fg)"
				>
					盲测会话异常：{errorMsg}
				</div>
			)}

			{!session || !stepView ? (
				<div className="flex flex-1 items-center justify-center p-8 text-xs text-(--text-secondary)">
					{errorMsg ? "盲测已暂停" : "正在读取成交日首柱及此前行情…"}
				</div>
			) : (
				<div className="grid flex-1 grid-cols-1 gap-4 p-4 lg:grid-cols-[minmax(0,1.45fr)_minmax(340px,1fr)]">
					{/* Left: Anti-Peeking 5m Candlestick Canvas */}
					<div className="flex flex-col gap-3 rounded-(--radius-4) border border-(--border-subtle) bg-(--surface-panel-base) p-4">
						<div className="flex flex-wrap items-center justify-between gap-2 text-xs">
							<span className="font-medium text-(--text-primary)">
								{safeVisibleBars[0]?.timestamp.length === 10 ? "日线" : "5 分钟 K 线"}盲测画布（按{" "}
								<kbd className="font-data">[</kbd> 回看 / <kbd className="font-data">]</kbd> 揭示下一根）
							</span>
							<div className="flex items-center gap-1.5">
								<Button
									type="button"
									size="xs"
									variant="outline"
									data-testid="blind-replay-step-prev"
									disabled={
										stepView.is_locked || stepView.current_step <= 0 || stepMutation.isPending || lockMutation.isPending
									}
									onClick={() => handleStepDelta(-1)}
								>
									[ 回退一根
								</Button>
								<Button
									type="button"
									size="xs"
									variant="outline"
									data-testid="blind-replay-step-next"
									disabled={
										stepView.is_locked ||
										stepView.current_step >= stepView.total_bars - 1 ||
										stepMutation.isPending ||
										lockMutation.isPending
									}
									onClick={() => handleStepDelta(1)}
								>
									揭示下一根 ]
								</Button>
							</div>
						</div>

						<div
							data-testid="blind-replay-visible-bars"
							data-visible-count={String(safeVisibleBars.length)}
							data-current-step={String(stepView.current_step)}
							data-watermark={String(stepView.replay_seen_watermark)}
							className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-2"
						>
							<svg viewBox={`0 0 ${SVG_W} ${SVG_H}`} role="img" aria-label="盲测 K 线图" className="h-64 w-full">
								{/* Masked Future Curtain (pre-lock strictly hides future bars) */}
								{!stepView.is_locked && futureMaskW > 0 && (
									<g>
										<rect
											x={futureMaskX}
											y={PAD_Y}
											width={futureMaskW}
											height={SVG_H - PAD_Y * 2}
											fill="var(--chart-future)"
										/>
										<text
											x={futureMaskX + futureMaskW / 2}
											y={SVG_H / 2}
											textAnchor="middle"
											fill="var(--text-tertiary)"
											fontSize={12}
										>
											未来区间严格遮蔽（锁盘前零下发）
										</text>
									</g>
								)}

								{/* Visible (and post-lock revealed) 5m candlesticks */}
								{allRenderedBars.map((bar) => {
									const cx = PAD_X + bar.bar_index * slotW + slotW / 2;
									const isUp = bar.close >= bar.open;
									const isFutureRevealed = bar.bar_index > stepView.current_step;
									const fill = isUp ? "var(--chart-series-up)" : "var(--chart-series-down)";
									const bodyTop = toY(Math.max(bar.open, bar.close));
									const bodyBottom = toY(Math.min(bar.open, bar.close));
									return (
										<g key={bar.bar_index} opacity={isFutureRevealed ? 0.55 : 1}>
											<line x1={cx} x2={cx} y1={toY(bar.high)} y2={toY(bar.low)} stroke={fill} strokeWidth={1.4} />
											<rect
												x={cx - candleW / 2}
												y={bodyTop}
												width={candleW}
												height={Math.max(2, bodyBottom - bodyTop)}
												fill={fill}
												rx={1}
											/>
										</g>
									);
								})}
							</svg>
						</div>

						{safeVisibleBars.length > 0 && (
							<div className="flex flex-wrap items-center justify-between gap-2 font-data text-xs text-(--text-secondary) tabular-nums">
								<span>最新可见柱：{safeVisibleBars.at(-1)?.timestamp}</span>
								<span>
									O {safeVisibleBars.at(-1)?.open.toFixed(2)} · H {safeVisibleBars.at(-1)?.high.toFixed(2)} · L{" "}
									{safeVisibleBars.at(-1)?.low.toFixed(2)} · C {safeVisibleBars.at(-1)?.close.toFixed(2)}
								</span>
							</div>
						)}
					</div>

					{/* Right: Decision Control Panel with 0px Non-Jumping Radio Geometry */}
					<aside
						aria-label="盲测决策与独立草稿栏"
						className="flex flex-col gap-3 rounded-(--radius-4) border border-(--border-subtle) bg-(--surface-panel-base) p-4 text-xs"
					>
						{/* FIXED-HEIGHT h-7 Caliber Slot ABOVE radio buttons -> 0px vertical shift when switching 首次盲测 / 回看 / 再次练习 */}
						<div className="flex h-7 items-center justify-between gap-2">
							<span className="font-semibold text-(--text-primary)">
								当前时点决策（第 {stepView.current_step + 1} 柱）
							</span>
							<span
								data-testid="blind-replay-caliber-badge"
								data-caliber={activeCaliber}
								className={`inline-flex h-6 items-center rounded-(--radius-2) border px-2 font-medium ${caliberBadgeStyle(activeCaliber)}`}
							>
								{BLIND_REPLAY_CALIBER_LABELS[activeCaliber]}
							</span>
						</div>

						{/* Fixed-geometry 3-option radio group (0px jump guaranteed on `[` rewind) */}
						<fieldset
							aria-label="盲测锁定决策选项"
							data-testid="blind-replay-decision-radios"
							className="grid grid-cols-3 gap-2 border-0 p-0"
						>
							{DECISION_ACTIONS.map((action) => {
								const checked = currentDraft.action === action;
								return (
									<label
										key={action}
										data-testid={`blind-replay-action-${action}`}
										className={`flex h-9 cursor-pointer items-center justify-center gap-1.5 rounded-(--radius-3) border px-2 font-medium transition-colors ${
											checked
												? "border-(--border-focus) bg-(--action-primary-bg) text-(--action-primary-fg)"
												: "border-(--border-default) bg-(--surface-canvas) text-(--text-primary)"
										} ${stepView.is_locked ? "pointer-events-none opacity-60" : ""}`}
									>
										<input
											type="radio"
											name="blind-replay-action"
											value={action}
											checked={checked}
											disabled={stepView.is_locked}
											onChange={() => updateCurrentDraft({ action })}
											className="sr-only"
										/>
										<span>{BLIND_REPLAY_ACTION_LABELS[action]}</span>
									</label>
								);
							})}
						</fieldset>

						<label className="space-y-1">
							<span className="text-(--text-secondary)">本柱独立推演草稿（切柱互不覆盖）</span>
							<textarea
								rows={3}
								ref={noteRef}
								data-testid="blind-replay-draft-note"
								disabled={stepView.is_locked}
								value={currentDraft.note}
								onChange={(e) => updateCurrentDraft({ note: e.currentTarget.value })}
								placeholder="记录当前柱的盘口结构、量价依据与风控触发条件…"
								className="w-full resize-none rounded-(--radius-3) border border-(--border-default) bg-(--surface-canvas) p-2.5 text-xs text-(--text-primary) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
							/>
						</label>

						{!stepView.is_locked ? (
							<Button
								key="lock"
								type="button"
								size="sm"
								data-testid="blind-replay-lock-btn"
								disabled={lockMutation.isPending || stepMutation.isPending}
								onClick={() =>
									lockMutation.mutate({
										sessionId: session.session_id,
										decisionStep: stepView.current_step,
										draft: currentDraft,
									})
								}
							>
								{lockMutation.isPending
									? "锁定并揭晓中…"
									: `锁定「${BLIND_REPLAY_ACTION_LABELS[currentDraft.action]}」并揭晓后续`}
							</Button>
						) : (
							<Button
								key="retry"
								type="button"
								size="sm"
								variant="outline"
								data-testid="blind-replay-retry-btn"
								disabled={retryMutation.isPending}
								onClick={() => retryMutation.mutate(session.session_id)}
							>
								{retryMutation.isPending ? "重置中…" : "再次练习（标注为再次练习）"}
							</Button>
						)}

						{/* Fixed footer note placed strictly BELOW controls so radio coordinates never shift */}
						<p className="text-(--text-tertiary)">
							防事后诸葛亮水位：当前柱 #{stepView.current_step + 1}，历史最高已看柱 #
							{stepView.replay_seen_watermark + 1}。
							{activeCaliber === "rewind_review"
								? "已回退查看旧柱，本次锁定将诚实记为「回看」。"
								: activeCaliber === "retry_practice"
									? "当前为重复训练回合，成绩记为「再次练习」。"
									: "当前保持未偷看前沿水位，锁定将记为「首次盲测」。"}
						</p>

						{/* Revealed Outcome Panel (STRICTLY post-lock only) */}
						{stepView.is_locked && stepView.revealed_outcome && (
							<div
								data-testid="blind-replay-outcome-panel"
								className="space-y-1.5 rounded-(--radius-3) border border-(--brand-accent) bg-(--surface-canvas) p-3 font-data tabular-nums"
							>
								<div className="font-sans text-xs font-semibold text-(--text-primary)">
									锁盘揭晓结果（口径：{BLIND_REPLAY_CALIBER_LABELS[activeCaliber]}）
								</div>
								<div className="flex justify-between">
									<span className="font-sans text-(--text-secondary)">决策价 → 终盘价</span>
									<span>
										{stepView.revealed_outcome.decision_price.toFixed(2)} →{" "}
										{stepView.revealed_outcome.final_price.toFixed(2)}
									</span>
								</div>
								<div className="flex justify-between">
									<span className="font-sans text-(--text-secondary)">后续自然波动</span>
									<span>
										{stepView.revealed_outcome.subsequent_return_rate >= 0 ? "+" : "−"}
										{(Math.abs(stepView.revealed_outcome.subsequent_return_rate) * 100).toFixed(2)}%
									</span>
								</div>
								<div className="flex justify-between">
									<span className="font-sans text-(--text-secondary)">按所选决策结果</span>
									<strong className="text-(--brand-accent)">
										{stepView.revealed_outcome.action_return_rate >= 0 ? "+" : "−"}
										{(Math.abs(stepView.revealed_outcome.action_return_rate) * 100).toFixed(2)}%
									</strong>
								</div>
							</div>
						)}
					</aside>
				</div>
			)}
		</section>
	);
}
