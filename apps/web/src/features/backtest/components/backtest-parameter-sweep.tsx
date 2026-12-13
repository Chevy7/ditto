import { useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import {
	DittoTable,
	type DittoTableColumn,
	MacroMiniChart,
	StageProgressBar,
	StatHeatmapGrid,
} from "@/components/data";
import { Button } from "@/components/ui/button";
import { useQueryClockStore } from "@/features/shell";
import { dateYearsBefore, isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import {
	type CapacityCurveResult,
	computeCapacityCurve,
	fetchClassicBacktestRecipes,
	type ParameterSweepCell,
	type ParameterSweepResult,
	runParameterSweep,
	runWalkForward,
	type WalkForwardFold,
	type WalkForwardResult,
} from "../api/dual-speed";
import type { CapacityCurvePoint } from "../types";

export interface BacktestParameterSweepProps {
	readonly defaultStrategyFamily?: string;
}

export function parseNumberList(raw: string, fallback: readonly number[]): number[] {
	const parsed = raw
		.split(/[,\s]+/u)
		.map((s) => s.trim())
		.filter((s) => s.length > 0)
		.map((s) => Number(s))
		.filter((n) => Number.isFinite(n));
	return parsed.length > 0 ? parsed : [...fallback];
}

export function BacktestParameterSweep({ defaultStrategyFamily = "custom-sweep" }: BacktestParameterSweepProps) {
	const clockMode = useQueryClockStore((s) => s.mode);
	const clockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const effectiveAsOf =
		clockMode === "historical" && clockAsOfDate && isValidIsoCalendarDate(clockAsOfDate) ? clockAsOfDate : null;

	const recipesQuery = useQuery({
		queryKey: ["backtest", "classic-recipes"],
		queryFn: fetchClassicBacktestRecipes,
		staleTime: 10 * 60_000,
	});

	const [expressionTemplate, setExpressionTemplate] = useState("ts_slope(etf.close, {win}) * ts_r2(etf.close, {win})");
	const [assetClass, setAssetClass] = useState<"stock" | "etf">("etf");
	const [rebalanceFreq, setRebalanceFreq] = useState<"daily" | "weekly" | "monthly">("weekly");
	const [priceMode, setPriceMode] = useState<"next_open" | "next_vwap" | "close">("next_open");
	const [paramXName, setParamXName] = useState("win");
	const [paramXRaw, setParamXRaw] = useState("10, 15, 20, 30, 60");
	const [paramYName, setParamYName] = useState("top_k");
	const [paramYRaw, setParamYRaw] = useState("2, 3, 4, 5, 6");
	const [startDate, setStartDate] = useState("2021-01-01");
	const [endDate, setEndDate] = useState(effectiveAsOf ?? new Date().toISOString().slice(0, 10));
	const [strategyFamily, setStrategyFamily] = useState(defaultStrategyFamily);

	const [result, setResult] = useState<ParameterSweepResult | null>(null);
	const [selectedCoord, setSelectedCoord] = useState<{ readonly row: number; readonly col: number } | null>(null);
	const [errorText, setErrorText] = useState<string | null>(null);
	const [walkForwardResult, setWalkForwardResult] = useState<WalkForwardResult | null>(null);
	const [walkForwardError, setWalkForwardError] = useState<string | null>(null);
	const [capacityResult, setCapacityResult] = useState<CapacityCurveResult | null>(null);
	const [capacityError, setCapacityError] = useState<string | null>(null);
	const abortRef = useRef<AbortController | null>(null);
	const wfAbortRef = useRef<AbortController | null>(null);
	const capAbortRef = useRef<AbortController | null>(null);

	useEffect(() => {
		if (!effectiveAsOf) return;
		if (endDate > effectiveAsOf) setEndDate(effectiveAsOf);
		if (startDate > effectiveAsOf) setStartDate(dateYearsBefore(effectiveAsOf, 1));
	}, [effectiveAsOf, endDate, startDate]);

	useEffect(
		() => () => {
			abortRef.current?.abort();
			wfAbortRef.current?.abort();
			capAbortRef.current?.abort();
		},
		[],
	);

	const resolveClampedWindow = () => {
		const clampedEnd = effectiveAsOf && endDate > effectiveAsOf ? effectiveAsOf : endDate;
		const clampedStart =
			startDate > clampedEnd
				? isValidIsoCalendarDate(clampedEnd)
					? dateYearsBefore(clampedEnd, 1)
					: clampedEnd
				: startDate;
		return { startDate: clampedStart, endDate: clampedEnd };
	};

	const sweepMutation = useMutation({
		mutationFn: async () => {
			abortRef.current?.abort();
			const controller = new AbortController();
			abortRef.current = controller;
			setErrorText(null);
			const win = resolveClampedWindow();
			const data = await runParameterSweep(
				{
					expressionTemplate: expressionTemplate.trim(),
					startDate: win.startDate,
					endDate: win.endDate,
					asOfDate: effectiveAsOf,
					paramXName: paramXName.trim() || "win",
					paramXValues: parseNumberList(paramXRaw, [10, 15, 20, 30, 60]),
					paramYName: paramYName.trim() || "top_k",
					paramYValues: parseNumberList(paramYRaw, [2, 3, 4, 5, 6]),
					assetClass,
					strategyFamily: strategyFamily.trim() || defaultStrategyFamily,
					rebalanceFreq,
					priceMode,
					topK: 3,
				},
				controller.signal,
			);
			return { controller, data };
		},
		onSuccess: ({ controller, data }) => {
			if (abortRef.current !== controller) return;
			setResult(data);
			if (data.bestXIndex !== null && data.bestYIndex !== null) {
				setSelectedCoord({ row: data.bestXIndex, col: data.bestYIndex });
			} else if (data.paramXValues.length > 0 && data.paramYValues.length > 0) {
				setSelectedCoord({ row: 0, col: 0 });
			}
		},
		onError: (err) => {
			if (err instanceof DOMException && err.name === "AbortError") return;
			setErrorText(err instanceof Error ? err.message : String(err));
		},
	});

	const walkForwardMutation = useMutation({
		mutationFn: async () => {
			wfAbortRef.current?.abort();
			const controller = new AbortController();
			wfAbortRef.current = controller;
			setWalkForwardError(null);
			const win = resolveClampedWindow();
			const data = await runWalkForward(
				{
					expressionTemplate: expressionTemplate.trim(),
					startDate: win.startDate,
					endDate: win.endDate,
					asOfDate: effectiveAsOf,
					paramName: paramXName.trim() || "win",
					paramValues: parseNumberList(paramXRaw, [10, 15, 20, 30, 60]),
					assetClass,
					strategyFamily: strategyFamily.trim() || defaultStrategyFamily,
					rebalanceFreq,
					priceMode,
					topK: 3,
				},
				controller.signal,
			);
			return { controller, data };
		},
		onSuccess: ({ controller, data }) => {
			if (wfAbortRef.current !== controller) return;
			setWalkForwardResult(data);
		},
		onError: (err) => {
			if (err instanceof DOMException && err.name === "AbortError") return;
			setWalkForwardError(err instanceof Error ? err.message : String(err));
		},
	});

	const capacityMutation = useMutation({
		mutationFn: async () => {
			capAbortRef.current?.abort();
			const controller = new AbortController();
			capAbortRef.current = controller;
			setCapacityError(null);
			const win = resolveClampedWindow();
			const xValues = parseNumberList(paramXRaw, [20]);
			const representativeX = activeCell?.paramX ?? xValues[0] ?? 20;
			const concreteExpr = expressionTemplate
				.trim()
				.replaceAll(`{${paramXName.trim() || "win"}}`, String(representativeX));
			const data = await computeCapacityCurve(
				{
					expression: concreteExpr,
					startDate: win.startDate,
					endDate: win.endDate,
					asOfDate: effectiveAsOf,
					assetClass,
					rebalanceFreq,
					priceMode,
					topK: Number(activeCell?.paramY ?? 3) || 3,
					capitalLevels: [500_000, 5_000_000, 20_000_000],
				},
				controller.signal,
			);
			return { controller, data };
		},
		onSuccess: ({ controller, data }) => {
			if (capAbortRef.current !== controller) return;
			setCapacityResult(data);
		},
		onError: (err) => {
			if (err instanceof DOMException && err.name === "AbortError") return;
			setCapacityError(err instanceof Error ? err.message : String(err));
		},
	});

	const cellMap = useMemo(() => {
		const map = new Map<string, ParameterSweepCell>();
		for (const cell of result?.cells ?? []) {
			map.set(`${cell.xIndex}:${cell.yIndex}`, cell);
		}
		return map;
	}, [result]);

	const activeCell: ParameterSweepCell | null = useMemo(() => {
		if (!result || !selectedCoord) return null;
		return cellMap.get(`${selectedCoord.row}:${selectedCoord.col}`) ?? result.cells[0] ?? null;
	}, [cellMap, result, selectedCoord]);

	const heatmapCells = useMemo(() => {
		if (!result) return [];
		return result.paramXValues.map((xVal, rowIdx) =>
			result.paramYValues.map((yVal, colIdx) => {
				const cell = cellMap.get(`${rowIdx}:${colIdx}`);
				// Backend builds sharpe_grid as grid_rows[y_index][x_index]
				const sharpe = cell?.sharpe ?? result.sharpeGrid[colIdx]?.[rowIdx] ?? null;
				const isBest = result.bestXIndex === rowIdx && result.bestYIndex === colIdx;
				return {
					value: sharpe,
					displayText: sharpe !== null && Number.isFinite(sharpe) ? sharpe.toFixed(2) : "—",
					detail: cell
						? `${result.paramXName}=${xVal}, ${result.paramYName}=${yVal} · 年化 ${cell.annualReturnPct.toFixed(1)}% · 回撤 ${cell.maxDrawdownPct.toFixed(1)}%`
						: `${result.paramXName}=${xVal}, ${result.paramYName}=${yVal}`,
					...(isBest ? { badge: "最优", highlighted: true } : {}),
				};
			}),
		);
	}, [cellMap, result]);

	const previewDates = useMemo(
		() => (activeCell?.navPreview ?? []).map((_, idx) => `T+${idx}`),
		[activeCell?.navPreview],
	);

	return (
		<div className="space-y-4" data-testid="backtest-parameter-sweep">
			{/* Controls + Cold-Start Recipe quick loader */}
			<section className="space-y-3 rounded-(--radius-md) border border-(--color-border) bg-(--color-surface-1) p-3 text-xs">
				<div className="flex flex-wrap items-center justify-between gap-2">
					<div>
						<h3 className="text-sm font-semibold text-(--color-foreground)">
							2D 参数邻域稳健性热图（Track 1 5×5 网格）
						</h3>
						<p className="text-xs text-(--color-foreground-secondary)">
							判别参数高原 vs 孤峰；网格试验自动计入策略族试验计数，驱动 DSR 与 CSCV PBO 防过拟合检验。
						</p>
					</div>
					<div className="flex flex-wrap items-center gap-2">
						<Button
							type="button"
							size="xs"
							variant="outline"
							disabled={walkForwardMutation.isPending}
							data-testid="sweep-walk-forward-btn"
							onClick={() => walkForwardMutation.mutate()}
						>
							{walkForwardMutation.isPending ? "Walk-Forward 检验中…" : "Walk-Forward OOS 检验"}
						</Button>
						<Button
							type="button"
							size="xs"
							variant="outline"
							disabled={capacityMutation.isPending}
							data-testid="sweep-capacity-btn"
							onClick={() => capacityMutation.mutate()}
						>
							{capacityMutation.isPending ? "测算容量中…" : "资金容量曲线 (50万–2000万)"}
						</Button>
						{sweepMutation.isPending ? (
							<Button
								type="button"
								size="xs"
								variant="outline"
								data-testid="sweep-cancel-btn"
								onClick={() => abortRef.current?.abort()}
							>
								取消扫描
							</Button>
						) : (
							<Button type="button" size="xs" data-testid="sweep-run-btn" onClick={() => sweepMutation.mutate()}>
								运行 5×5 参数扫描
							</Button>
						)}
					</div>
				</div>

				{(recipesQuery.data ?? []).length > 0 && (
					<div className="flex flex-wrap items-center gap-2 border-t border-(--color-border-subtle) pt-2">
						<span className="font-medium text-(--color-foreground-secondary)">冷启动经典配方：</span>
						{(recipesQuery.data ?? []).map((recipe) => (
							<button
								key={recipe.recipeId}
								type="button"
								data-testid={`sweep-recipe-${recipe.recipeId}`}
								onClick={() => {
									setExpressionTemplate(recipe.expressionTemplate);
									setAssetClass(recipe.assetClass);
									setRebalanceFreq(recipe.rebalanceFreq);
									setPriceMode(recipe.priceMode);
									setParamXName(recipe.sweepParamXName);
									setParamXRaw(recipe.sweepParamXValues.join(", "));
									setParamYName(recipe.sweepParamYName);
									setParamYRaw(recipe.sweepParamYValues.join(", "));
									setStrategyFamily(recipe.recipeId);
								}}
								className="rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-0) px-2 py-0.5 text-xs text-(--color-foreground) hover:border-(--brand-accent) hover:text-(--brand-accent)"
							>
								{recipe.title}
							</button>
						))}
					</div>
				)}

				<div className="grid grid-cols-1 gap-2 md:grid-cols-2 lg:grid-cols-4">
					<label className="space-y-1 lg:col-span-2">
						<span className="text-(--color-foreground-secondary)">参数模板表达式</span>
						<input
							type="text"
							value={expressionTemplate}
							onChange={(e) => setExpressionTemplate(e.target.value)}
							className="h-8 w-full rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-2 font-mono text-xs"
						/>
					</label>
					<label className="space-y-1">
						<span className="text-(--color-foreground-secondary)">X 轴 ({paramXName})</span>
						<input
							type="text"
							value={paramXRaw}
							onChange={(e) => setParamXRaw(e.target.value)}
							className="h-8 w-full rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-2 font-data text-xs"
						/>
					</label>
					<label className="space-y-1">
						<span className="text-(--color-foreground-secondary)">Y 轴 ({paramYName})</span>
						<input
							type="text"
							value={paramYRaw}
							onChange={(e) => setParamYRaw(e.target.value)}
							className="h-8 w-full rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-2 font-data text-xs"
						/>
					</label>
					<label className="space-y-1">
						<span className="text-(--color-foreground-secondary)">开始日</span>
						<input
							type="date"
							value={startDate}
							onChange={(e) => setStartDate(e.target.value)}
							className="h-8 w-full rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-2 font-data text-xs"
						/>
					</label>
					<label className="space-y-1">
						<span className="text-(--color-foreground-secondary)">结束日</span>
						<input
							type="date"
							value={endDate}
							max={effectiveAsOf ?? undefined}
							onChange={(e) => setEndDate(e.target.value)}
							className="h-8 w-full rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-2 font-data text-xs"
						/>
					</label>
					<label className="space-y-1">
						<span className="text-(--color-foreground-secondary)">执行价模式</span>
						<select
							value={priceMode}
							onChange={(e) => setPriceMode(e.target.value as "next_open" | "next_vwap" | "close")}
							className="h-8 w-full rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-2 text-xs"
						>
							<option value="next_open">次日开盘 (next_open)</option>
							<option value="next_vwap">次日均价 (next_vwap)</option>
							<option value="close">当日收盘 (close)</option>
						</select>
					</label>
					<label className="space-y-1">
						<span className="text-(--color-foreground-secondary)">资产 / 调仓</span>
						<div className="flex gap-1">
							<select
								aria-label="资产类别"
								value={assetClass}
								onChange={(e) => setAssetClass(e.target.value as "stock" | "etf")}
								className="h-8 flex-1 rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-2 text-xs"
							>
								<option value="etf">ETF</option>
								<option value="stock">A 股</option>
							</select>
							<select
								aria-label="调仓频率"
								value={rebalanceFreq}
								onChange={(e) => setRebalanceFreq(e.target.value as "daily" | "weekly" | "monthly")}
								className="h-8 flex-1 rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-2 text-xs"
							>
								<option value="daily">日频</option>
								<option value="weekly">周频</option>
								<option value="monthly">月频</option>
							</select>
						</div>
					</label>
				</div>
			</section>

			{sweepMutation.isPending && (
				<StageProgressBar
					title="正在向量化求解 2D 参数网格"
					currentStage="simulating_days"
					progressPct={55}
					cancellable
					onCancel={() => abortRef.current?.abort()}
					testId="sweep-progress-bar"
				/>
			)}

			{errorText && (
				<p
					role="alert"
					className="rounded-(--radius-sm) border border-(--color-risk-critical-fg) p-3 text-xs text-(--color-risk-critical-fg)"
				>
					参数扫描失败：{errorText}
				</p>
			)}

			{result && (
				<div className="grid grid-cols-1 gap-4 xl:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)]">
					<StatHeatmapGrid
						title={`2D 参数高原热图 · Sharpe (${result.paramXName} × ${result.paramYName})`}
						ariaLabel="2D 参数高原热图"
						rowHeaderLabel={result.paramXName}
						rowLabels={result.paramXValues.map((v) => `${result.paramXName}=${v}`)}
						colLabels={result.paramYValues.map((v) => `${result.paramYName}=${v}`)}
						cells={heatmapCells}
						activeCell={selectedCoord}
						onSelectCell={(row, col) => setSelectedCoord({ row, col })}
						legendHint={`高原平滑度 ${(result.plateauSmoothnessScore * 100).toFixed(1)}% · 累计试验 ${result.trialCount} 次 · 耗时 ${(result.elapsedMs / 1000).toFixed(2)}s`}
						testId="parameter-sweep-heatmap"
					/>

					<aside
						data-testid="sweep-cell-detail"
						className="space-y-3 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3"
					>
						<div className="flex items-center justify-between gap-2">
							<h4 className="text-xs font-semibold text-(--color-foreground)">
								{activeCell
									? `所选参数格：${result.paramXName}=${activeCell.paramX}, ${result.paramYName}=${activeCell.paramY}`
									: "点击左侧任意参数格查看净值曲线与稳健性"}
							</h4>
							{result.pbo && (
								<span
									data-testid="sweep-pbo-badge"
									className={`rounded-(--radius-xs) border px-1.5 py-0.5 font-data text-xs tabular-nums ${
										result.pbo.pbo <= 0.25
											? "border-(--color-risk-normal) text-(--color-risk-normal)"
											: result.pbo.pbo <= 0.5
												? "border-(--color-risk-warning) text-(--color-risk-warning-fg)"
												: "border-(--color-risk-critical-fg) text-(--color-risk-critical-fg)"
									}`}
								>
									CSCV PBO {(result.pbo.pbo * 100).toFixed(1)}%
								</span>
							)}
						</div>

						{activeCell && (
							<>
								<dl className="grid grid-cols-2 gap-2 text-xs sm:grid-cols-3">
									<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2">
										<dt className="text-(--color-foreground-secondary)">Sharpe</dt>
										<dd className="mt-0.5 font-data text-sm font-semibold tabular-nums">
											{activeCell.sharpe.toFixed(2)}
										</dd>
									</div>
									<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2">
										<dt className="text-(--color-foreground-secondary)">年化收益</dt>
										<dd className="mt-0.5 font-data text-sm font-semibold tabular-nums">
											{activeCell.annualReturnPct >= 0 ? "+" : "−"}
											{Math.abs(activeCell.annualReturnPct).toFixed(2)}%
										</dd>
									</div>
									<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2">
										<dt className="text-(--color-foreground-secondary)">最大回撤</dt>
										<dd className="mt-0.5 font-data text-sm font-semibold tabular-nums">
											{activeCell.maxDrawdownPct.toFixed(2)}%
										</dd>
									</div>
									<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2">
										<dt className="text-(--color-foreground-secondary)">Calmar</dt>
										<dd className="mt-0.5 font-data text-sm font-semibold tabular-nums">
											{activeCell.calmar.toFixed(2)}
										</dd>
									</div>
									<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2">
										<dt className="text-(--color-foreground-secondary)">总换手(倍)</dt>
										<dd className="mt-0.5 font-data text-sm font-semibold tabular-nums">
											{activeCell.totalTurnover.toFixed(2)}x
										</dd>
									</div>
									{result.dsr && (
										<div className="rounded-(--radius-xs) border border-(--color-border-subtle) bg-(--color-surface-0) p-2">
											<dt className="text-(--color-foreground-secondary)">DSR 显著概率</dt>
											<dd className="mt-0.5 font-data text-sm font-semibold tabular-nums">
												{(result.dsr.deflatedSharpeProb * 100).toFixed(1)}%
											</dd>
										</div>
									)}
								</dl>

								{activeCell.navPreview.length > 0 && (
									<MacroMiniChart
										title={`净值预览 (${result.paramXName}=${activeCell.paramX}, ${result.paramYName}=${activeCell.paramY})`}
										ariaLabel="所选参数格净值预览曲线"
										dates={previewDates}
										height={180}
										series={[
											{
												id: "sweep-cell-nav",
												label: `${result.paramXName}=${activeCell.paramX}, ${result.paramYName}=${activeCell.paramY}`,
												values: activeCell.navPreview,
												color: "var(--chart-run-1)",
												lineStyle: "solid",
											},
										]}
									/>
								)}
							</>
						)}
					</aside>
				</div>
			)}

			{walkForwardError && (
				<p
					role="alert"
					data-testid="sweep-walk-forward-error"
					className="rounded-(--radius-sm) border border-(--color-risk-critical-fg) p-3 text-xs text-(--color-risk-critical-fg)"
				>
					Walk-Forward OOS 检验失败：{walkForwardError}
				</p>
			)}
			{walkForwardResult && (
				<section
					data-testid="sweep-walk-forward-result"
					className="space-y-2 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3 text-xs"
				>
					<div className="flex flex-wrap items-center justify-between gap-2">
						<h4 className="font-semibold text-(--color-foreground)">Walk-Forward 样本外（OOS）切分验证</h4>
						<span className="font-data text-(--color-foreground-secondary) tabular-nums">
							OOS 均值 Sharpe {walkForwardResult.oosSharpeMean.toFixed(2)} · IS/OOS 保持比{" "}
							{walkForwardResult.isOosSharpeRatio.toFixed(2)} · 正收益折占比{" "}
							{(walkForwardResult.oosPositiveFoldRatio * 100).toFixed(0)}% · DSR{" "}
							{(walkForwardResult.dsr.deflatedSharpeProb * 100).toFixed(1)}%
						</span>
					</div>
					<DittoTable<WalkForwardFold>
						tableId="sweep-walk-forward-folds"
						caption="Walk-Forward 样本外折次绩效"
						rows={walkForwardResult.folds}
						getRowKey={(f) => String(f.foldIndex)}
						columns={
							[
								{ id: "fold", header: "折次", sortKey: "foldIndex", render: (f) => `#${f.foldIndex + 1}` },
								{
									id: "train",
									header: "训练期 (IS)",
									render: (f) => `${f.trainStart} → ${f.trainEnd}`,
								},
								{
									id: "test",
									header: "样本外 (OOS)",
									render: (f) => `${f.testStart} → ${f.testEnd}`,
								},
								{
									id: "isSharpe",
									header: "IS Sharpe",
									numeric: true,
									sortKey: "inSampleSharpe",
									render: (f) => <span className="font-data tabular-nums">{f.inSampleSharpe.toFixed(2)}</span>,
								},
								{
									id: "oosSharpe",
									header: "OOS Sharpe",
									numeric: true,
									sortKey: "outOfSampleSharpe",
									render: (f) => <span className="font-data tabular-nums">{f.outOfSampleSharpe.toFixed(2)}</span>,
								},
								{
									id: "oosRet",
									header: "OOS 年化",
									numeric: true,
									sortKey: "outOfSampleAnnualReturnPct",
									render: (f) => (
										<span className="font-data tabular-nums">{f.outOfSampleAnnualReturnPct.toFixed(2)}%</span>
									),
								},
							] satisfies readonly DittoTableColumn<WalkForwardFold>[]
						}
						emptyMessage="暂无样本外折次数据。"
					/>
				</section>
			)}

			{capacityError && (
				<p
					role="alert"
					data-testid="sweep-capacity-error"
					className="rounded-(--radius-sm) border border-(--color-risk-critical-fg) p-3 text-xs text-(--color-risk-critical-fg)"
				>
					资金容量测算失败：{capacityError}
				</p>
			)}
			{capacityResult && (
				<section
					data-testid="sweep-capacity-result"
					className="space-y-2 rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-1) p-3 text-xs"
				>
					<h4 className="font-semibold text-(--color-foreground)">资金容量曲线（50万 / 500万 / 2,000万）</h4>
					<DittoTable<CapacityCurvePoint>
						tableId="sweep-capacity-curve"
						caption="不同资金规模容量与冲击拖累"
						rows={capacityResult.points}
						getRowKey={(p) => String(p.capitalCny)}
						columns={
							[
								{
									id: "capital",
									header: "资金规模",
									numeric: true,
									sortKey: "capitalCny",
									render: (p) => (
										<span className="font-data tabular-nums">{(p.capitalCny / 10_000).toFixed(0)} 万</span>
									),
								},
								{
									id: "ann",
									header: "年化收益",
									numeric: true,
									sortKey: "annualReturnPct",
									render: (p) => <span className="font-data tabular-nums">{p.annualReturnPct.toFixed(2)}%</span>,
								},
								{
									id: "sharpe",
									header: "Sharpe",
									numeric: true,
									sortKey: "sharpe",
									render: (p) => <span className="font-data tabular-nums">{p.sharpe.toFixed(2)}</span>,
								},
								{
									id: "drag",
									header: "费滑拖累",
									numeric: true,
									sortKey: "costDragPct",
									render: (p) => <span className="font-data tabular-nums">{p.costDragPct.toFixed(2)}%</span>,
								},
								{
									id: "capped",
									header: "ADV 截断单",
									numeric: true,
									sortKey: "advCappedOrders",
									render: (p) => <span className="font-data tabular-nums">{p.advCappedOrders}</span>,
								},
							] satisfies readonly DittoTableColumn<CapacityCurvePoint>[]
						}
						emptyMessage="暂无容量测算点。"
					/>
				</section>
			)}
		</div>
	);
}
