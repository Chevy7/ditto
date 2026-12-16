import type { CSSProperties, ReactNode } from "react";
import { useCallback, useEffect, useRef, useState } from "react";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";

const MIN_WIDTH_PCT = 30;
const MAX_WIDTH_PCT = 65;
const DEFAULT_WIDTH_PCT = 45;
const DEFAULT_STORAGE_KEY = "ditto.quick-chart-width-pct";

function clampWidthPct(value: number): number {
	return Math.min(MAX_WIDTH_PCT, Math.max(MIN_WIDTH_PCT, Math.round(value)));
}

function readStoredWidth(storageKey: string): number {
	try {
		const raw = window.localStorage.getItem(storageKey);
		if (!raw) return DEFAULT_WIDTH_PCT;
		const parsed = Number(raw);
		if (!Number.isFinite(parsed)) return DEFAULT_WIDTH_PCT;
		return clampWidthPct(parsed);
	} catch {
		return DEFAULT_WIDTH_PCT;
	}
}

function writeStoredWidth(storageKey: string, value: number): void {
	try {
		window.localStorage.setItem(storageKey, String(clampWidthPct(value)));
	} catch {
		// Ignore quota or disabled storage errors.
	}
}

export interface LinkedQuickChartSplitProps {
	/** Primary list or table pane on the left. */
	readonly children: ReactNode;
	/** Whether the right-side quick chart drawer is open. */
	readonly open: boolean;
	readonly onClose: () => void;
	readonly title?: string;
	readonly subtitle?: string;
	/** Optional action to expand into full `/instruments/$id` view. */
	readonly onExpandFullScreen?: (() => void) | undefined;
	/** Right-pane quick chart body (rendered only when `open` is true). */
	readonly chartContent?: ReactNode;
	/** Element to restore focus to when closed via Esc or close button. */
	readonly returnFocusEl?: HTMLElement | null;
	readonly storageKey?: string;
}

export function LinkedQuickChartSplit({
	children,
	open,
	onClose,
	title,
	subtitle,
	onExpandFullScreen,
	chartContent,
	returnFocusEl,
	storageKey = DEFAULT_STORAGE_KEY,
}: LinkedQuickChartSplitProps) {
	const containerRef = useRef<HTMLDivElement | null>(null);
	const [widthPct, setWidthPct] = useState<number>(() => readStoredWidth(storageKey));
	const draggingRef = useRef(false);

	const updateWidth = useCallback(
		(next: number) => {
			const clamped = clampWidthPct(next);
			setWidthPct(clamped);
			writeStoredWidth(storageKey, clamped);
		},
		[storageKey],
	);

	const handleClose = useCallback(() => {
		onClose();
		requestAnimationFrame(() => {
			if (returnFocusEl?.isConnected) {
				returnFocusEl.focus({ preventScroll: true });
			}
		});
	}, [onClose, returnFocusEl]);

	useEffect(() => {
		if (!open) return;
		return attachGlobalShortcuts({
			onEscape: () => {
				handleClose();
				return true;
			},
		});
	}, [open, handleClose]);

	useEffect(() => {
		const onPointerMove = (event: PointerEvent) => {
			if (!draggingRef.current) return;
			const rect = containerRef.current?.getBoundingClientRect();
			if (!rect || rect.width <= 0) return;
			const rightWidth = rect.right - event.clientX;
			const nextPct = (rightWidth / rect.width) * 100;
			updateWidth(nextPct);
		};
		const onPointerUp = () => {
			draggingRef.current = false;
		};
		window.addEventListener("pointermove", onPointerMove);
		window.addEventListener("pointerup", onPointerUp);
		return () => {
			window.removeEventListener("pointermove", onPointerMove);
			window.removeEventListener("pointerup", onPointerUp);
		};
	}, [updateWidth]);

	const handleSeparatorKeyDown = (event: React.KeyboardEvent<HTMLButtonElement>) => {
		const step = event.shiftKey ? 5 : 2;
		if (event.key === "ArrowLeft") {
			event.preventDefault();
			updateWidth(widthPct + step);
		} else if (event.key === "ArrowRight") {
			event.preventDefault();
			updateWidth(widthPct - step);
		} else if (event.key === "Home") {
			event.preventDefault();
			updateWidth(MIN_WIDTH_PCT);
		} else if (event.key === "End") {
			event.preventDefault();
			updateWidth(MAX_WIDTH_PCT);
		}
	};

	return (
		<div
			ref={containerRef}
			data-slot="linked-quick-chart-split"
			className={
				open
					? "flex min-h-0 flex-1 flex-col lg:flex-row lg:overflow-hidden"
					: "flex min-h-0 flex-1 flex-col lg:flex-row"
			}
		>
			<div data-scroll-pane="primary" className={open ? "min-h-0 min-w-0 flex-1 lg:overflow-y-auto" : "min-w-0 flex-1"}>
				{children}
			</div>
			{open && (
				<>
					<button
						type="button"
						aria-label={`调整联动 K 线分屏宽度（当前 ${widthPct}%）`}
						data-testid="quick-chart-resizer"
						onPointerDown={() => {
							draggingRef.current = true;
						}}
						onKeyDown={handleSeparatorKeyDown}
						className="hidden w-1.5 shrink-0 cursor-col-resize border-0 bg-(--color-border-subtle) p-0 transition-colors hover:bg-(--brand-accent) lg:block"
					/>
					<aside
						aria-label="联动 K 线快查分屏"
						data-testid="linked-quick-chart-pane"
						data-width-pct={widthPct}
						style={{ "--shell-quick-chart-width": `${widthPct}%` } as CSSProperties}
						className="flex min-h-0 w-full shrink-0 flex-col border-t border-(--color-border) bg-(--color-surface-1) lg:w-(--shell-quick-chart-width) lg:border-t-0 lg:border-l"
					>
						<div className="flex items-center justify-between gap-2 border-b border-(--color-border) px-3 py-2">
							<div className="min-w-0">
								<h2 className="truncate text-sm font-semibold text-(--color-foreground)">{title ?? "联动 K 线快查"}</h2>
								{subtitle && (
									<p className="truncate font-data text-xs text-(--color-foreground-tertiary)">{subtitle}</p>
								)}
							</div>
							<div className="flex shrink-0 items-center gap-1.5">
								{onExpandFullScreen && (
									<button
										type="button"
										data-testid="quick-chart-expand"
										onClick={onExpandFullScreen}
										className="rounded border border-(--color-border) bg-(--color-surface-2) px-2 py-1 text-xs text-(--color-foreground) hover:bg-(--color-interaction-hover-subtle-bg)"
									>
										展开全屏
									</button>
								)}
								<button
									type="button"
									aria-label="关闭联动 K 线分屏"
									data-testid="quick-chart-close"
									onClick={handleClose}
									className="rounded border border-(--color-border) bg-(--color-surface-2) px-2 py-1 text-xs text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
								>
									收起 (Esc)
								</button>
							</div>
						</div>
						<div data-scroll-pane="quick-chart" className="min-h-0 flex-1 overflow-y-auto p-3">
							{chartContent}
						</div>
					</aside>
				</>
			)}
		</div>
	);
}
