import { Button } from "@/components/ui/button";

export interface StageStep {
	readonly id: string;
	readonly label: string;
}

export const BACKTEST_EXECUTION_STAGES: readonly StageStep[] = [
	{ id: "loading_data", label: "读取行情" },
	{ id: "computing_signals", label: "计算信号" },
	{ id: "simulating_days", label: "逐日撮合" },
	{ id: "computing_tearsheet", label: "生成报告" },
	{ id: "publishing_report", label: "保存报告" },
];

export interface StageProgressBarProps {
	readonly title: string;
	readonly currentStage: string;
	readonly progressPct: number | null;
	readonly stages?: readonly StageStep[];
	readonly detailText?: string;
	readonly cancellable?: boolean;
	readonly cancelling?: boolean;
	readonly onCancel?: () => void;
	readonly testId?: string;
}

export function StageProgressBar({
	title,
	currentStage,
	progressPct,
	stages = BACKTEST_EXECUTION_STAGES,
	detailText,
	cancellable = false,
	cancelling = false,
	onCancel,
	testId = "stage-progress-bar",
}: StageProgressBarProps) {
	const clampedPct =
		progressPct !== null && Number.isFinite(progressPct) && progressPct >= 0 && progressPct <= 100 ? progressPct : null;
	const activeIndex = stages.findIndex((step) => step.id === currentStage);

	return (
		<section
			aria-label={title}
			data-testid={testId}
			data-stage={currentStage}
			className="rounded-(--radius-md) border border-(--color-border) bg-(--color-surface-1) p-3"
		>
			<div className="mb-2 flex flex-wrap items-center justify-between gap-2">
				<div className="flex items-center gap-2">
					<span className="text-xs font-semibold text-(--color-foreground)">{title}</span>
					{clampedPct !== null && (
						<span className="font-data text-xs font-medium text-(--brand-accent) tabular-nums">
							{clampedPct.toFixed(0)}%
						</span>
					)}
					{detailText && (
						<span className="font-data text-xs text-(--color-foreground-secondary) tabular-nums">{detailText}</span>
					)}
				</div>
				{cancellable && onCancel && (
					<Button
						type="button"
						variant="outline"
						size="xs"
						disabled={cancelling}
						data-testid={`${testId}-cancel`}
						onClick={onCancel}
					>
						{cancelling ? "正在取消…" : "立即取消"}
					</Button>
				)}
			</div>

			<div
				role="progressbar"
				aria-label={title}
				aria-valuemin={0}
				aria-valuemax={100}
				aria-valuenow={clampedPct === null ? undefined : Math.round(clampedPct)}
				className="w-full"
			>
				<svg
					viewBox="0 0 100 6"
					preserveAspectRatio="none"
					aria-hidden="true"
					className="h-2 w-full rounded-(--radius-xs)"
				>
					<rect x="0" y="0" width="100" height="6" rx="1" fill="var(--color-surface-strip)" />
					{clampedPct !== null && <rect x="0" y="0" width={clampedPct} height="6" rx="1" fill="var(--brand-accent)" />}
				</svg>
			</div>

			<ol className="mt-2 flex flex-wrap items-center gap-2 text-xs">
				{stages.map((step, index) => {
					const isDone = activeIndex > index;
					const isActive = activeIndex === index;
					return (
						<li
							key={step.id}
							data-step-state={isDone ? "done" : isActive ? "active" : "pending"}
							className={`rounded-(--radius-sm) border px-2 py-0.5 ${
								isActive
									? "border-(--brand-accent) bg-(--color-surface-0) font-medium text-(--brand-accent)"
									: isDone
										? "border-(--color-border-subtle) bg-(--color-surface-0) text-(--color-foreground)"
										: "border-(--color-border-subtle) text-(--color-foreground-secondary)"
							}`}
						>
							{isDone ? "✓ " : isActive ? "● " : ""}
							{step.label}
						</li>
					);
				})}
			</ol>
		</section>
	);
}
