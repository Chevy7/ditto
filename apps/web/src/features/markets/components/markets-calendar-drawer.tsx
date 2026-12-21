import { InstrumentAutocomplete, type InstrumentAutocompleteOption } from "@/components/data";
import { Button } from "@/components/ui/button";
import { DittoDateInput } from "@/components/ui/ditto-date-input";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { useInstrumentSearchOptions } from "@/entities/instrument";

export interface CalendarPersonalEventDrawerProps {
	readonly open: boolean;
	readonly onOpenChange: (open: boolean) => void;
	readonly editingEventId: string | null;
	readonly isHistorical: boolean;
	readonly isPending: boolean;
	readonly formDate: string;
	readonly onFormDateChange: (value: string) => void;
	readonly formCategory: string;
	readonly onFormCategoryChange: (value: string) => void;
	readonly formTitle: string;
	readonly onFormTitleChange: (value: string) => void;
	readonly formInstrument: InstrumentAutocompleteOption | null;
	readonly onFormInstrumentChange: (value: InstrumentAutocompleteOption | null) => void;
	readonly formNotes: string;
	readonly onFormNotesChange: (value: string) => void;
	readonly onCancelEdit: () => void;
	readonly onSubmit: () => void;
}

const INPUT_CLASS =
	"rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2.5 py-1.5 font-data text-xs text-(--text-primary) focus-visible:outline-2 focus-visible:outline-(--border-focus)";

export function CalendarPersonalEventDrawer({
	open,
	onOpenChange,
	editingEventId,
	isHistorical,
	isPending,
	formDate,
	onFormDateChange,
	formCategory,
	onFormCategoryChange,
	formTitle,
	onFormTitleChange,
	formInstrument,
	onFormInstrumentChange,
	formNotes,
	onFormNotesChange,
	onCancelEdit,
	onSubmit,
}: CalendarPersonalEventDrawerProps) {
	const instrumentSearch = useInstrumentSearchOptions(formInstrument ? [formInstrument] : []);

	return (
		<Sheet open={open} onOpenChange={onOpenChange}>
			<SheetContent side="right" className="w-full max-w-[440px]">
				<SheetHeader>
					<SheetTitle>{editingEventId ? "编辑个人备忘事件" : "新增个人备忘事件"}</SheetTitle>
					<SheetDescription>保存在本机 SQLite，自动纳入月历与持仓联动视图。</SheetDescription>
				</SheetHeader>
				<section
					aria-label="个人自定义日历事件"
					data-info-level="l2"
					data-info-unit="calendar-personal-form"
					className="mt-4 space-y-3 text-xs"
				>
					<div className="grid gap-3 sm:grid-cols-2">
						<div className="grid gap-1 text-(--text-secondary)">
							<span>日期</span>
							<DittoDateInput
								ariaLabel="个人事件日期"
								value={formDate}
								onChange={onFormDateChange}
								disabled={isHistorical}
							/>
						</div>
						<label className="grid gap-1 text-(--text-secondary)">
							分类
							<select
								aria-label="个人事件分类"
								value={formCategory}
								disabled={isHistorical}
								onChange={(e) => onFormCategoryChange(e.currentTarget.value)}
								className={INPUT_CLASS}
							>
								<option value="personal">个人备忘</option>
								<option value="research">调研纪要</option>
								<option value="rebalance">调仓复查</option>
							</select>
						</label>
					</div>

					<label className="grid gap-1 text-(--text-secondary)">
						标题
						<input
							aria-label="事件标题"
							type="text"
							disabled={isHistorical}
							placeholder="如：半导体产业链纪要复核"
							value={formTitle}
							onChange={(e) => onFormTitleChange(e.currentTarget.value)}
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
						onSelect={onFormInstrumentChange}
						testId="calendar-instrument-autocomplete"
					/>

					<label className="grid gap-1 text-(--text-secondary)">
						备注
						<textarea
							aria-label="事件备注"
							rows={3}
							disabled={isHistorical}
							placeholder="记录检查点、持仓计划或触发条件…"
							value={formNotes}
							onChange={(e) => onFormNotesChange(e.currentTarget.value)}
							className={`${INPUT_CLASS} resize-y font-sans`}
						/>
					</label>

					{isHistorical && (
						<p className="rounded-(--radius-3) border border-(--border-warning) bg-(--status-warn-bg) px-2.5 py-1.5 text-(--status-warn-fg)">
							历史快照只读模式下不可新增或修改个人事件。
						</p>
					)}

					<div className="flex items-center justify-end gap-2 border-t border-(--border-subtle) pt-3">
						<Button
							type="button"
							size="sm"
							variant="secondary"
							onClick={() => {
								onCancelEdit();
								onOpenChange(false);
							}}
						>
							取消
						</Button>
						<Button
							type="button"
							size="sm"
							variant="default"
							data-testid="calendar-personal-submit"
							disabled={isHistorical || isPending || !formTitle.trim()}
							onClick={onSubmit}
						>
							{isPending ? "保存中…" : editingEventId ? "保存修改" : "添加个人事件"}
						</Button>
					</div>
				</section>
			</SheetContent>
		</Sheet>
	);
}
