import { FilterDrawerTrigger } from "@/components/layout";
import { Button } from "@/components/ui/button";
import { DittoDateInput } from "@/components/ui/ditto-date-input";
import { SegmentedControl } from "@/components/ui/segmented-control";
import type { ScreenerChangeItemResponse, ScreenerSpecResponse } from "../api/screener";
import type { ScreenerChangeFilter, ScreenerViewTab } from "../model/screener-view-types";

export interface ScreenerToolbarProps {
	readonly changeFilter: ScreenerChangeFilter;
	readonly onSelectChangeFilter: (next: ScreenerChangeFilter) => void;
	readonly changeItems: readonly ScreenerChangeItemResponse[];
	readonly activeTab: ScreenerViewTab;
	readonly onToggleRunTab: () => void;
	readonly runCandidatesCount: number | null;
	readonly activeRulesCount: number;
	readonly rulesDrawerOpen: boolean;
	readonly onToggleRulesDrawer: () => void;
	readonly watchedScreeners: readonly ScreenerSpecResponse[];
	readonly currentScreenerId: string;
	readonly onLoadWatched: (spec: ScreenerSpecResponse) => void;
	readonly onDeleteWatched: () => void;
	readonly isHistoricalReadOnly: boolean;
	readonly clockAsOfDate: string | null;
	readonly observationDate: string;
	readonly onObservationDateChange: (raw: string) => void;
	readonly watchPending: boolean;
	readonly onWatch: () => void;
	readonly draftPending: boolean;
	readonly onConvertToDraft: () => void;
	readonly runPending: boolean;
	readonly onRunScreener: () => void;
}

export function ScreenerToolbar({
	changeFilter,
	onSelectChangeFilter,
	changeItems,
	activeTab,
	onToggleRunTab,
	runCandidatesCount,
	activeRulesCount,
	rulesDrawerOpen,
	onToggleRulesDrawer,
	watchedScreeners,
	currentScreenerId,
	onLoadWatched,
	onDeleteWatched,
	isHistoricalReadOnly,
	clockAsOfDate,
	observationDate,
	onObservationDateChange,
	watchPending,
	onWatch,
	draftPending,
	onConvertToDraft,
	runPending,
	onRunScreener,
}: ScreenerToolbarProps) {
	return (
		<header className="flex min-h-10 shrink-0 flex-nowrap items-center justify-between gap-2 overflow-x-auto border-b border-(--border-subtle) px-4 py-1">
			<div className="flex flex-wrap items-center gap-2.5">
				<h1 className="ditto-page-title font-semibold text-(--text-primary)">选股器</h1>
				<SegmentedControl<ScreenerChangeFilter>
					ariaLabel="穿越方向筛选"
					size="xs"
					value={changeFilter}
					onValueChange={onSelectChangeFilter}
					options={[
						{ value: "all", label: `全部 (${changeItems.length})`, testId: "screener-filter-all" },
						{
							value: "added",
							label: `新增 (${changeItems.filter((i) => i.sources.some((s) => s.change_kind === "added")).length})`,
							testId: "screener-filter-added",
						},
						{
							value: "exited",
							label: `退出 (${changeItems.filter((i) => i.sources.some((s) => s.change_kind === "exited")).length})`,
							testId: "screener-filter-exited",
						},
					]}
				/>
				<button
					type="button"
					aria-pressed={activeTab === "run"}
					onClick={onToggleRunTab}
					className={`h-7 rounded-(--radius-3) border px-2 text-xs font-medium ${
						activeTab === "run"
							? "border-(--brand-accent) bg-(--interaction-selected-bg) text-(--text-primary)"
							: "border-(--border-subtle) bg-(--surface-panel-base) text-(--text-secondary)"
					}`}
				>
					即时运行 ({runCandidatesCount ?? "—"})
				</button>
				<FilterDrawerTrigger
					label={`编辑筛选条件 (${activeRulesCount})`}
					active={rulesDrawerOpen}
					onClick={onToggleRulesDrawer}
					testId="screener-rules-drawer-trigger"
				/>
				{watchedScreeners.length > 0 && (
					<>
						<select
							aria-label="载入已关注筛选器"
							value=""
							onChange={(e) => {
								const picked = watchedScreeners.find((item) => item.screener_id === e.currentTarget.value);
								if (picked) onLoadWatched(picked);
							}}
							className="h-7 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2 text-xs text-(--text-primary)"
						>
							<option value="">已跟踪预设 ({watchedScreeners.length})</option>
							{watchedScreeners.map((spec) => (
								<option key={spec.screener_id} value={spec.screener_id}>
									{spec.name}
								</option>
							))}
						</select>
						{watchedScreeners.some((s) => s.screener_id === currentScreenerId) && (
							<Button
								type="button"
								size="xs"
								variant="destructive"
								data-testid="screener-delete-watched-btn"
								onClick={onDeleteWatched}
							>
								删除此跟踪筛选
							</Button>
						)}
					</>
				)}
				{isHistoricalReadOnly && (
					<span
						data-testid="screener-historical-readonly-badge"
						className="rounded-(--radius-2) border border-(--risk-medium-fg)/40 bg-(--risk-medium-bg) px-1.5 py-0.5 text-xs font-medium text-(--risk-medium-fg)"
					>
						历史快照只读（≤ {clockAsOfDate}）
					</span>
				)}
			</div>

			<div className="flex flex-wrap items-center gap-1.5 text-xs">
				<div className="inline-flex items-center gap-1 text-(--text-tertiary)">
					<span>观察日</span>
					<DittoDateInput
						ariaLabel="选股观察日"
						max={isHistoricalReadOnly && clockAsOfDate ? clockAsOfDate : undefined}
						value={observationDate}
						onChange={onObservationDateChange}
					/>
				</div>
				<Button
					variant="outline"
					size="xs"
					disabled={isHistoricalReadOnly || watchPending}
					title={isHistoricalReadOnly ? "历史快照只读模式下不可保存跟踪" : undefined}
					onClick={onWatch}
				>
					加入每日跟踪
				</Button>
				<Button
					variant="outline"
					size="xs"
					disabled={isHistoricalReadOnly || draftPending}
					title={isHistoricalReadOnly ? "历史快照只读模式下不可创建策略草稿" : undefined}
					onClick={onConvertToDraft}
					data-testid="screener-to-strategy-draft"
				>
					{draftPending ? "转换中…" : "转为策略草稿"}
				</Button>
				<Button
					variant="default"
					size="xs"
					disabled={runPending}
					onClick={onRunScreener}
					data-testid="screener-run-button"
				>
					{runPending ? "运行中…" : isHistoricalReadOnly ? "运行筛选（只读）" : "运行筛选"}
				</Button>
			</div>
		</header>
	);
}
