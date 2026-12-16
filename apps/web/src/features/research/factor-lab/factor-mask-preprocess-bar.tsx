import type {
	FactorMaskConfig,
	FactorPreprocessConfig,
	NeutralizationModeParam,
	TradableMaskSummary,
} from "../api/factor-lab";

export interface FactorMaskPreprocessBarProps {
	readonly mask: FactorMaskConfig;
	readonly onMaskChange: (next: FactorMaskConfig) => void;
	readonly preprocess: FactorPreprocessConfig;
	readonly onPreprocessChange: (next: FactorPreprocessConfig) => void;
	readonly maskSummary: TradableMaskSummary | null;
}

const BOARD_OPTIONS = [
	{ id: "MAIN", label: "主板" },
	{ id: "CHINEXT", label: "创业板" },
	{ id: "STAR", label: "科创板" },
	{ id: "BSE", label: "北交所" },
] as const;

const NEUTRALIZATION_OPTIONS: readonly { readonly id: NeutralizationModeParam; readonly label: string }[] = [
	{ id: "none", label: "无中性化" },
	{ id: "industry_size", label: "行业+市值" },
	{ id: "cne6_lite", label: "CNE6-Lite 6 风格+行业" },
] as const;

export function FactorMaskPreprocessBar({
	mask,
	onMaskChange,
	preprocess,
	onPreprocessChange,
	maskSummary,
}: FactorMaskPreprocessBarProps) {
	const toggleBoard = (boardId: string) => {
		const has = mask.allowedBoards.includes(boardId);
		const nextBoards = has ? mask.allowedBoards.filter((item) => item !== boardId) : [...mask.allowedBoards, boardId];
		if (nextBoards.length === 0) return;
		onMaskChange({ ...mask, allowedBoards: nextBoards });
	};

	return (
		<section
			aria-label="可交易池掩码与预处理流水线"
			data-testid="factor-mask-preprocess-bar"
			className="space-y-2 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) px-3 py-2.5 text-xs"
		>
			<div className="flex flex-wrap items-center gap-2">
				<span className="font-semibold text-(--color-foreground)">可交易池掩码：</span>
				{(
					[
						{ field: "excludeSt", label: "排除 ST/*ST" },
						{ field: "excludeSuspended", label: "排除停牌" },
						{ field: "excludeOneWordLimit", label: "排除一字板" },
						{ field: "excludeRecentUnlock30d", label: "30日解禁排雷" },
						{ field: "excludeRecentHolderReduce30d", label: "30日减持排雷" },
						{ field: "excludeRecentEarningsLoss30d", label: "业绩预亏排雷" },
					] as const
				).map((item) => {
					const active = mask[item.field];
					return (
						<button
							key={item.field}
							type="button"
							aria-pressed={active}
							data-testid={`factor-mask-${item.field}`}
							onClick={() => onMaskChange({ ...mask, [item.field]: !active })}
							className={`rounded-(--radius-sm) border px-2 py-0.5 transition-colors focus-visible:outline-2 focus-visible:outline-(--border-focus) ${
								active
									? "border-(--brand-accent) bg-(--color-surface-0) font-medium text-(--brand-accent)"
									: "border-(--color-border-subtle) text-(--color-foreground-secondary)"
							}`}
						>
							{active ? "✓ " : ""}
							{item.label}
						</button>
					);
				})}

				<span className="text-(--color-border)">|</span>
				{BOARD_OPTIONS.map((board) => {
					const active = mask.allowedBoards.includes(board.id);
					return (
						<button
							key={board.id}
							type="button"
							aria-pressed={active}
							data-testid={`factor-board-${board.id}`}
							onClick={() => toggleBoard(board.id)}
							className={`rounded-(--radius-xs) border px-1.5 py-0.5 ${
								active
									? "border-(--color-border) bg-(--color-surface-0) font-medium text-(--color-foreground)"
									: "border-(--color-border-subtle) text-(--color-foreground-secondary)"
							}`}
						>
							{board.label}
						</button>
					);
				})}

				<label className="inline-flex items-center gap-1 text-(--color-foreground-secondary)">
					<span>次新≥</span>
					<input
						type="number"
						min={0}
						max={365}
						aria-label="次新上市天数阈值"
						value={mask.minListingDays}
						onChange={(e) => onMaskChange({ ...mask, minListingDays: Math.max(0, Number(e.target.value) || 0) })}
						className="h-6 w-14 rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-1 font-data text-right text-xs text-(--color-foreground) tabular-nums"
					/>
					<span>日</span>
				</label>

				<label className="inline-flex items-center gap-1 text-(--color-foreground-secondary)">
					<span>ADV20≥</span>
					<input
						type="number"
						min={0}
						step={500}
						aria-label="最低20日日均成交额（万元）"
						value={Math.round(mask.minAdv20d / 10_000)}
						onChange={(e) => onMaskChange({ ...mask, minAdv20d: Math.max(0, Number(e.target.value) || 0) * 10_000 })}
						className="h-6 w-16 rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-1 font-data text-right text-xs text-(--color-foreground) tabular-nums"
					/>
					<span>万</span>
				</label>

				{maskSummary && (
					<span
						data-testid="factor-mask-summary"
						className="ml-auto font-data text-xs text-(--color-foreground-secondary) tabular-nums"
					>
						合格 {maskSummary.eligibleRows.toLocaleString("zh-CN")} / {maskSummary.totalRows.toLocaleString("zh-CN")} 行
					</span>
				)}
			</div>

			<div className="flex flex-wrap items-center gap-2 border-t border-(--color-border-subtle) pt-2">
				<span className="font-semibold text-(--color-foreground)">预处理流水线：</span>
				{(
					[
						{ field: "winsorizeMad", label: `MAD 去极值 (${preprocess.madMultiplier}×)` },
						{ field: "fillIndustryMedian", label: "行业中位数填充" },
					] as const
				).map((step, idx) => {
					const active = preprocess[step.field];
					return (
						<span key={step.field} className="inline-flex items-center gap-1.5">
							{idx > 0 && <span className="text-(--color-foreground-secondary)">→</span>}
							<button
								type="button"
								aria-pressed={active}
								data-testid={`factor-preprocess-${step.field}`}
								onClick={() => onPreprocessChange({ ...preprocess, [step.field]: !active })}
								className={`rounded-(--radius-sm) border px-2 py-0.5 transition-colors focus-visible:outline-2 focus-visible:outline-(--border-focus) ${
									active
										? "border-(--brand-accent) bg-(--color-surface-0) font-medium text-(--brand-accent)"
										: "border-(--color-border-subtle) text-(--color-foreground-secondary)"
								}`}
							>
								{active ? "✓ " : ""}
								{step.label}
							</button>
						</span>
					);
				})}
				<span className="text-(--color-foreground-secondary)">→</span>
				<fieldset
					aria-label="中性化模式"
					data-testid="factor-neutralization-selector"
					className="inline-flex flex-wrap items-center gap-1 border-0 p-0"
				>
					{NEUTRALIZATION_OPTIONS.map((option) => {
						const active = preprocess.neutralizationMode === option.id;
						return (
							<button
								key={option.id}
								type="button"
								aria-pressed={active}
								data-testid={`factor-neutralization-${option.id}`}
								onClick={() =>
									onPreprocessChange({
										...preprocess,
										neutralizationMode: option.id,
										neutralizeIndustrySize: option.id === "industry_size",
									})
								}
								className={`rounded-(--radius-sm) border px-2 py-0.5 transition-colors focus-visible:outline-2 focus-visible:outline-(--border-focus) ${
									active
										? "border-(--brand-accent) bg-(--color-surface-0) font-medium text-(--brand-accent)"
										: "border-(--color-border-subtle) text-(--color-foreground-secondary)"
								}`}
							>
								{active ? "✓ " : ""}
								{option.label}
							</button>
						);
					})}
				</fieldset>
				<span className="text-(--color-foreground-secondary)">→</span>
				<button
					type="button"
					aria-pressed={preprocess.standardize}
					data-testid="factor-preprocess-standardize"
					onClick={() => onPreprocessChange({ ...preprocess, standardize: !preprocess.standardize })}
					className={`rounded-(--radius-sm) border px-2 py-0.5 transition-colors focus-visible:outline-2 focus-visible:outline-(--border-focus) ${
						preprocess.standardize
							? "border-(--brand-accent) bg-(--color-surface-0) font-medium text-(--brand-accent)"
							: "border-(--color-border-subtle) text-(--color-foreground-secondary)"
					}`}
				>
					{preprocess.standardize ? "✓ " : ""}
					Z-Score 标准化
				</button>
			</div>
		</section>
	);
}
