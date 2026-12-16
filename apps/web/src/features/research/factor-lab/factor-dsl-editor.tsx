import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import type { AssetClassParam, FactorLabPreset, FactorSchemaDictionary } from "../api/factor-lab";
import {
	type DslCompletionItem,
	type DslErrorLocation,
	type DslHighlightKind,
	extractTokenBeforeCursor,
	matchDslCompletions,
	tokenizeDslExpression,
} from "./dsl-syntax";

const HIGHLIGHT_CLASS_BY_KIND: Record<DslHighlightKind, string> = {
	plain: "text-(--color-foreground)",
	field: "font-medium text-(--brand-accent)",
	operator: "font-medium text-(--chart-run-2)",
	number: "text-(--color-foreground)",
	keyword: "text-(--color-foreground-secondary)",
};

export interface FactorDslEditorProps {
	readonly expression: string;
	readonly onExpressionChange: (next: string) => void;
	readonly assetClass: AssetClassParam;
	readonly onAssetClassChange: (next: AssetClassParam) => void;
	readonly holdingPeriod: number;
	readonly onHoldingPeriodChange: (next: number) => void;
	readonly startDate: string;
	readonly endDate: string;
	readonly onStartDateChange: (next: string) => void;
	readonly onEndDateChange: (next: string) => void;
	readonly clockAsOfDate: string | null;
	readonly presets: readonly FactorLabPreset[];
	readonly dictionary: FactorSchemaDictionary | undefined;
	readonly activeUniverseLabel: string | null;
	readonly evaluating: boolean;
	readonly errorLocation: DslErrorLocation | null;
	readonly elapsedMs: number | null;
	readonly onEvaluate: (override?: {
		readonly expression?: string;
		readonly assetClass?: AssetClassParam;
		readonly holdingPeriod?: number;
	}) => void;
	readonly onCancel: () => void;
	readonly onOpenUniverseDrawer: () => void;
	readonly onOpenCatalogDrawer: () => void;
}

const NAMESPACE_GROUPS = [
	{ id: "eq", label: "个股 eq.*" },
	{ id: "fin", label: "财务 fin.*" },
	{ id: "etf", label: "ETF etf.*" },
	{ id: "macro", label: "宏观 macro.*" },
	{ id: "op", label: "算子 ts_/cs_" },
] as const;

const HOLDING_PERIODS = [1, 5, 10, 20] as const;

export function FactorDslEditor({
	expression,
	onExpressionChange,
	assetClass,
	onAssetClassChange,
	holdingPeriod,
	onHoldingPeriodChange,
	startDate,
	endDate,
	onStartDateChange,
	onEndDateChange,
	clockAsOfDate,
	presets,
	dictionary,
	activeUniverseLabel,
	evaluating,
	errorLocation,
	elapsedMs,
	onEvaluate,
	onCancel,
	onOpenUniverseDrawer,
	onOpenCatalogDrawer,
}: FactorDslEditorProps) {
	const textareaRef = useRef<HTMLTextAreaElement | null>(null);
	const [sidebarOpen, setSidebarOpen] = useState(true);
	const [activeGroup, setActiveGroup] = useState<(typeof NAMESPACE_GROUPS)[number]["id"]>(
		assetClass === "etf" ? "etf" : "eq",
	);

	// Sync schema dictionary namespace when switching asset class between Stock and ETF
	useEffect(() => {
		setActiveGroup((prev) => {
			if (assetClass === "etf" && prev === "eq") return "etf";
			if (assetClass === "stock" && prev === "etf") return "eq";
			return prev;
		});
	}, [assetClass]);
	const [dictSearch, setDictSearch] = useState("");
	const [hoveredDoc, setHoveredDoc] = useState<string | null>(null);
	const [cursorPos, setCursorPos] = useState(expression.length);
	const [completionIndex, setCompletionIndex] = useState(0);
	const [completionDismissed, setCompletionDismissed] = useState(false);
	const highlightedTokens = useMemo(() => tokenizeDslExpression(expression), [expression]);
	const highlightPreRef = useRef<HTMLPreElement | null>(null);

	const { token: currentToken, start: tokenStart } = useMemo(
		() => extractTokenBeforeCursor(expression, cursorPos),
		[expression, cursorPos],
	);

	const completions = useMemo(
		() => (completionDismissed ? [] : matchDslCompletions(dictionary, currentToken, 8)),
		[completionDismissed, currentToken, dictionary],
	);

	const insertAtCursor = useCallback(
		(snippet: string, replaceTokenStart?: number) => {
			const el = textareaRef.current;
			const selStart = replaceTokenStart ?? el?.selectionStart ?? expression.length;
			const selEnd = el?.selectionEnd ?? expression.length;
			const next = `${expression.slice(0, selStart)}${snippet}${expression.slice(selEnd)}`;
			onExpressionChange(next);
			setCompletionDismissed(true);
			const nextCursor = snippet.endsWith("()") ? selStart + snippet.length - 1 : selStart + snippet.length;
			setCursorPos(nextCursor);
			window.requestAnimationFrame(() => {
				if (textareaRef.current) {
					textareaRef.current.focus();
					textareaRef.current.setSelectionRange(nextCursor, nextCursor);
				}
			});
		},
		[expression, onExpressionChange],
	);

	const acceptCompletion = useCallback(
		(item: DslCompletionItem) => {
			insertAtCursor(item.insertText, tokenStart);
		},
		[insertAtCursor, tokenStart],
	);

	const handleEditorKeyDown = useCallback(
		(event: React.KeyboardEvent<HTMLTextAreaElement>) => {
			if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
				event.preventDefault();
				onEvaluate();
				return;
			}
			if (completions.length > 0) {
				if (event.key === "ArrowDown") {
					event.preventDefault();
					setCompletionIndex((idx) => (idx + 1) % completions.length);
					return;
				}
				if (event.key === "ArrowUp") {
					event.preventDefault();
					setCompletionIndex((idx) => (idx - 1 + completions.length) % completions.length);
					return;
				}
				if (event.key === "Tab" || (event.key === "Enter" && !event.shiftKey)) {
					const picked = completions[completionIndex] ?? completions[0];
					if (picked) {
						event.preventDefault();
						acceptCompletion(picked);
						return;
					}
				}
				if (event.key === "Escape") {
					event.preventDefault();
					setCompletionDismissed(true);
				}
			}
		},
		[acceptCompletion, completionIndex, completions, onEvaluate],
	);

	const filteredFields = useMemo(() => {
		const q = dictSearch.trim().toLowerCase();
		return (dictionary?.fields ?? []).filter((f) => {
			if (activeGroup !== "op" && f.namespace !== activeGroup) return false;
			if (!q) return true;
			return f.name.toLowerCase().includes(q) || f.label.toLowerCase().includes(q);
		});
	}, [activeGroup, dictSearch, dictionary?.fields]);

	const filteredOperators = useMemo(() => {
		const q = dictSearch.trim().toLowerCase();
		return (dictionary?.operators ?? []).filter((op) => {
			if (!q) return true;
			return op.name.toLowerCase().includes(q) || op.description.toLowerCase().includes(q);
		});
	}, [dictSearch, dictionary?.operators]);

	return (
		<section
			aria-label="Factor Lab DSL 编辑器"
			data-testid="factor-dsl-editor"
			className="rounded-(--radius-md) border border-(--color-border) bg-(--color-surface-1)"
		>
			{/* Single compact toolbar row with geometry-locked CTA slot (0px shift across short/long formulas) */}
			<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--color-border-subtle) px-3 py-2 lg:flex-nowrap">
				<div className="flex min-w-0 flex-wrap items-center gap-2">
					<Button
						type="button"
						variant="outline"
						size="xs"
						aria-expanded={sidebarOpen}
						data-testid="factor-dict-toggle"
						onClick={() => setSidebarOpen((open) => !open)}
					>
						{sidebarOpen ? "收起字段字典" : "展开字段字典"}
					</Button>

					<fieldset aria-label="资产类别" className="inline-flex rounded-(--radius-sm) border border-(--color-border)">
						{(
							[
								{ id: "stock", label: "A 股" },
								{ id: "etf", label: "ETF" },
							] as const
						).map((item) => (
							<button
								key={item.id}
								type="button"
								aria-pressed={assetClass === item.id}
								data-testid={`factor-asset-${item.id}`}
								onClick={() => onAssetClassChange(item.id)}
								className={`px-2.5 py-1 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-(--border-focus) ${
									assetClass === item.id
										? "bg-(--brand-accent) text-(--brand-accent-fg)"
										: "bg-(--color-surface-0) text-(--color-foreground-secondary) hover:text-(--color-foreground)"
								}`}
							>
								{item.label}
							</button>
						))}
					</fieldset>

					<fieldset aria-label="持有期" className="inline-flex items-center gap-1 border-0 p-0 text-xs">
						<span className="text-(--color-foreground-secondary)">持有期</span>
						{HOLDING_PERIODS.map((h) => (
							<button
								key={h}
								type="button"
								aria-pressed={holdingPeriod === h}
								data-testid={`factor-horizon-btn-${h}`}
								onClick={() => onHoldingPeriodChange(h)}
								className={`rounded-(--radius-xs) border px-1.5 py-0.5 font-data text-xs tabular-nums focus-visible:outline-2 focus-visible:outline-(--border-focus) ${
									holdingPeriod === h
										? "border-(--brand-accent) bg-(--color-surface-0) font-medium text-(--brand-accent)"
										: "border-(--color-border-subtle) text-(--color-foreground-secondary) hover:text-(--color-foreground)"
								}`}
							>
								{h}d
							</button>
						))}
					</fieldset>

					<label className="inline-flex items-center gap-1 text-xs text-(--color-foreground-secondary)">
						<span>起</span>
						<input
							type="date"
							aria-label="评估起始日"
							value={startDate}
							onChange={(e) => onStartDateChange(e.target.value)}
							className="h-7 rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-1.5 font-data text-xs text-(--color-foreground)"
						/>
					</label>
					<label className="inline-flex items-center gap-1 text-xs text-(--color-foreground-secondary)">
						<span>止</span>
						<input
							type="date"
							aria-label="评估截止日"
							value={endDate}
							max={clockAsOfDate ?? undefined}
							onChange={(e) => onEndDateChange(e.target.value)}
							className="h-7 rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-1.5 font-data text-xs text-(--color-foreground)"
						/>
					</label>
					{clockAsOfDate && (
						<span
							data-testid="factor-clock-cutoff"
							className="rounded-(--radius-xs) border border-(--brand-accent) px-1.5 py-0.5 font-data text-xs text-(--brand-accent)"
						>
							PIT 截断 {clockAsOfDate}
						</span>
					)}
				</div>

				<div className="flex shrink-0 items-center gap-2">
					<Button
						type="button"
						variant="outline"
						size="xs"
						data-testid="factor-open-universe-drawer"
						onClick={onOpenUniverseDrawer}
					>
						{activeUniverseLabel ? `资产池：${activeUniverseLabel}` : "资产池抽屉"}
					</Button>
					<Button
						type="button"
						variant="outline"
						size="xs"
						data-testid="factor-open-catalog-drawer"
						onClick={onOpenCatalogDrawer}
					>
						因子库浏览
					</Button>
					{evaluating ? (
						<Button type="button" variant="outline" size="xs" data-testid="factor-eval-cancel" onClick={onCancel}>
							取消评估
						</Button>
					) : (
						<Button type="button" size="xs" data-testid="factor-eval-run" onClick={() => onEvaluate()}>
							立即评估 ⌘Enter
						</Button>
					)}
				</div>
			</div>

			{/* Cold-start classic presets strip */}
			{presets.length > 0 && (
				<div
					data-testid="factor-presets-bar"
					className="flex flex-wrap items-center gap-2 border-b border-(--color-border-subtle) bg-(--color-surface-0) px-3 py-1.5 text-xs"
				>
					<span className="font-medium text-(--color-foreground-secondary)">内置经典配方：</span>
					{presets.map((preset) => (
						<button
							key={preset.presetId}
							type="button"
							data-testid={`factor-preset-${preset.presetId}`}
							onClick={() => {
								onExpressionChange(preset.expression);
								onAssetClassChange(preset.assetClass);
								onHoldingPeriodChange(preset.holdingPeriod);
								onEvaluate({
									expression: preset.expression,
									assetClass: preset.assetClass,
									holdingPeriod: preset.holdingPeriod,
								});
							}}
							title={preset.description}
							className="rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-1) px-2 py-0.5 text-xs text-(--color-foreground) transition-colors hover:border-(--brand-accent) hover:text-(--brand-accent) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
						>
							{preset.name}
						</button>
					))}
					{elapsedMs !== null && (
						<span
							data-testid="factor-eval-elapsed"
							className="ml-auto font-data text-xs text-(--color-foreground-secondary) tabular-nums"
						>
							上次耗时 {(elapsedMs / 1000).toFixed(2)}s
						</span>
					)}
				</div>
			)}

			{/* Collapsible Schema Dictionary + DSL Textarea */}
			<div className="grid grid-cols-1 lg:grid-cols-[minmax(0,18rem)_minmax(0,1fr)]">
				{sidebarOpen && (
					<aside
						aria-label="字段字典与算子速查"
						data-testid="factor-schema-sidebar"
						className="flex flex-col border-b border-(--color-border-subtle) bg-(--color-surface-0) p-2.5 lg:border-r lg:border-b-0"
					>
						<input
							type="search"
							aria-label="搜索字段或算子"
							placeholder="搜索 eq./fin./etf./macro. 或算子…"
							value={dictSearch}
							onChange={(e) => setDictSearch(e.target.value)}
							className="mb-2 h-7 w-full rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-1) px-2 text-xs text-(--color-foreground) placeholder:text-(--color-foreground-secondary)"
						/>
						<div className="mb-2 flex flex-wrap gap-1">
							{NAMESPACE_GROUPS.map((group) => (
								<button
									key={group.id}
									type="button"
									aria-pressed={activeGroup === group.id}
									data-testid={`factor-dict-group-${group.id}`}
									onClick={() => setActiveGroup(group.id)}
									className={`rounded-(--radius-xs) border px-1.5 py-0.5 text-xs ${
										activeGroup === group.id
											? "border-(--brand-accent) bg-(--color-surface-1) font-medium text-(--brand-accent)"
											: "border-(--color-border-subtle) text-(--color-foreground-secondary)"
									}`}
								>
									{group.label}
								</button>
							))}
						</div>

						<div className="max-h-44 space-y-1 overflow-y-auto pr-1">
							{activeGroup === "op"
								? filteredOperators.map((op) => (
										<button
											key={op.name}
											type="button"
											data-testid={`factor-insert-op-${op.name}`}
											onMouseEnter={() => setHoveredDoc(`${op.signature} — ${op.description} (${op.category})`)}
											onFocus={() => setHoveredDoc(`${op.signature} — ${op.description} (${op.category})`)}
											onClick={() => insertAtCursor(`${op.name}()`)}
											className="flex w-full items-center justify-between gap-2 rounded-(--radius-xs) px-2 py-1 text-left text-xs hover:bg-(--color-interaction-hover-subtle-bg) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
										>
											<span className="font-mono font-medium text-(--color-foreground)">{op.name}</span>
											<span className="truncate text-(--color-foreground-secondary)">{op.description}</span>
										</button>
									))
								: filteredFields.map((field) => (
										<button
											key={field.name}
											type="button"
											data-testid={`factor-insert-field-${field.name}`}
											onMouseEnter={() =>
												setHoveredDoc(
													`${field.name} · ${field.label} | 单位 ${field.unit || "—"} | 波次 ${field.wave} | PIT ${field.pitRule}`,
												)
											}
											onFocus={() =>
												setHoveredDoc(
													`${field.name} · ${field.label} | 单位 ${field.unit || "—"} | 波次 ${field.wave} | PIT ${field.pitRule}`,
												)
											}
											onClick={() => insertAtCursor(field.name)}
											className="flex w-full items-center justify-between gap-2 rounded-(--radius-xs) px-2 py-1 text-left text-xs hover:bg-(--color-interaction-hover-subtle-bg) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
										>
											<span className="font-mono font-medium text-(--color-foreground)">{field.name}</span>
											<span className="truncate text-(--color-foreground-secondary)">{field.label}</span>
										</button>
									))}
						</div>

						<div
							data-testid="factor-dict-doc-hint"
							className="mt-2 border-t border-(--color-border-subtle) pt-1.5 text-xs text-(--color-foreground-secondary)"
						>
							{hoveredDoc ?? "悬停查看单位/波次/PIT 口径，点击直接插入光标处。"}
						</div>
					</aside>
				)}

				<div className="relative flex flex-col p-3 lg:col-span-1">
					<label
						htmlFor="factor-dsl-input"
						className="mb-1 flex items-center justify-between text-xs text-(--color-foreground-secondary)"
					>
						<span>Polars 跨表 DSL 表达式（支持局部绑定 `ret = ...;`，幂运算 `^`，以及 eq.*/fin.*/etf.*/macro.*）</span>
						<span className="font-data tabular-nums">{expression.length} / 2000 字符</span>
					</label>
					<div className="relative h-28 overflow-hidden rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-0)">
						<pre
							ref={highlightPreRef}
							aria-hidden="true"
							data-testid="factor-dsl-highlight-layer"
							className="pointer-events-none absolute inset-0 m-0 h-28 overflow-hidden whitespace-pre-wrap break-words p-2.5 font-mono text-sm leading-relaxed"
						>
							{highlightedTokens.map((tok) => (
								<span key={tok.start} className={HIGHLIGHT_CLASS_BY_KIND[tok.kind]}>
									{tok.text}
								</span>
							))}
							{expression.endsWith("\n") ? " " : null}
						</pre>
						<textarea
							id="factor-dsl-input"
							ref={textareaRef}
							rows={4}
							spellCheck={false}
							value={expression}
							onScroll={(e) => {
								if (highlightPreRef.current) {
									highlightPreRef.current.scrollTop = e.currentTarget.scrollTop;
									highlightPreRef.current.scrollLeft = e.currentTarget.scrollLeft;
								}
							}}
							onChange={(e) => {
								onExpressionChange(e.target.value);
								setCursorPos(e.target.selectionStart ?? e.target.value.length);
								setCompletionIndex(0);
								setCompletionDismissed(false);
							}}
							onSelect={(e) => {
								setCursorPos(e.currentTarget.selectionStart ?? expression.length);
							}}
							onKeyDown={handleEditorKeyDown}
							placeholder="示例：ret = eq.close / ts_delay(eq.close, 20) - 1; cs_rank(ret)"
							className="relative z-10 h-28 w-full resize-none overflow-y-auto bg-transparent p-2.5 font-mono text-sm leading-relaxed text-transparent caret-(--color-foreground) selection:bg-(--color-interaction-active-bg) placeholder:text-(--color-foreground-secondary) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
						/>
					</div>

					{/* Lightweight inline autocomplete popover (zero Monaco overhead) */}
					{completions.length > 0 && (
						<div
							role="listbox"
							aria-label="DSL 自动补全建议"
							data-testid="factor-dsl-completions"
							className="mt-1 max-h-40 overflow-y-auto rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-0) p-1"
						>
							{completions.map((item, idx) => (
								<button
									key={`${item.kind}-${item.label}`}
									type="button"
									role="option"
									aria-selected={idx === completionIndex}
									onMouseDown={(e) => {
										e.preventDefault();
										acceptCompletion(item);
									}}
									className={`flex w-full items-center justify-between gap-2 rounded-(--radius-xs) px-2 py-1 text-left text-xs ${
										idx === completionIndex
											? "bg-(--color-interaction-hover-subtle-bg) font-medium text-(--brand-accent)"
											: "text-(--color-foreground)"
									}`}
								>
									<span className="font-mono">{item.label}</span>
									<span className="truncate text-(--color-foreground-secondary)">
										{item.detail} · {item.meta}
									</span>
								</button>
							))}
						</div>
					)}

					{/* Inline line:column syntax error diagnostic */}
					{errorLocation && (
						<div
							role="alert"
							data-testid="factor-dsl-error"
							className="mt-2 rounded-(--radius-sm) border border-(--color-risk-critical-fg) bg-(--color-surface-0) px-2.5 py-2 text-xs text-(--color-risk-critical-fg)"
						>
							<div className="font-medium">
								语法/语义错误（第 {errorLocation.line} 行，第 {errorLocation.column} 列）：{errorLocation.message}
							</div>
							{errorLocation.lineText && (
								<pre className="mt-1 overflow-x-auto font-mono text-xs text-(--color-foreground)">
									{errorLocation.lineText}
									{"\n"}
									{" ".repeat(Math.max(0, errorLocation.column - 1))}^
								</pre>
							)}
						</div>
					)}
				</div>
			</div>
		</section>
	);
}
