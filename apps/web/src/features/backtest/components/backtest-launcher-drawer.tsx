import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { DittoDateInput } from "@/components/ui/ditto-date-input";
import { QuantNumberField } from "@/components/ui/quant-number-field";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";

export interface BacktestLauncherDrawerProps {
	readonly open: boolean;
	readonly onOpenChange: (open: boolean) => void;
	readonly trackMode: "track1" | "track2";
	readonly onTrackModeChange: (mode: "track1" | "track2") => void;
	readonly createForm?: ReactNode;
	readonly fastExpression: string;
	readonly onFastExpressionChange: (value: string) => void;
	readonly fastStartDate: string;
	readonly onFastStartDateChange: (value: string) => void;
	readonly fastEndDate: string;
	readonly onFastEndDateChange: (value: string) => void;
	readonly maxEndDate?: string | null;
	readonly fastPriceMode: "next_open" | "next_vwap" | "close";
	readonly onFastPriceModeChange: (value: "next_open" | "next_vwap" | "close") => void;
	readonly fastAssetClass: "stock" | "etf";
	readonly onFastAssetClassChange: (value: "stock" | "etf") => void;
	readonly fastRebalanceFreq: "daily" | "weekly" | "monthly";
	readonly onFastRebalanceFreqChange: (value: "daily" | "weekly" | "monthly") => void;
	readonly fastImpactY: number;
	readonly onFastImpactYChange: (value: number) => void;
	readonly fastMaxAdv: number;
	readonly onFastMaxAdvChange: (value: number) => void;
	readonly isPending: boolean;
	readonly errorText: string | null;
	readonly onSubmitFastScreen: () => void;
	readonly onCancelFastScreen: () => void;
}

export function BacktestLauncherDrawer({
	open,
	onOpenChange,
	trackMode,
	onTrackModeChange,
	createForm,
	fastExpression,
	onFastExpressionChange,
	fastStartDate,
	onFastStartDateChange,
	fastEndDate,
	onFastEndDateChange,
	maxEndDate,
	fastPriceMode,
	onFastPriceModeChange,
	fastAssetClass,
	onFastAssetClassChange,
	fastRebalanceFreq,
	onFastRebalanceFreqChange,
	fastImpactY,
	onFastImpactYChange,
	fastMaxAdv,
	onFastMaxAdvChange,
	isPending,
	errorText,
	onSubmitFastScreen,
	onCancelFastScreen,
}: BacktestLauncherDrawerProps) {
	const trackOptions = createForm
		? ([
				{ value: "track1", label: "Track 1 极速初筛", testId: "launcher-tab-track1" },
				{ value: "track2", label: "Track 2 写实终验", testId: "launcher-tab-track2" },
			] as const)
		: ([{ value: "track1", label: "Track 1 极速初筛", testId: "launcher-tab-track1" }] as const);

	return (
		<Sheet open={open} onOpenChange={onOpenChange}>
			<SheetContent className="w-full max-w-xl overflow-y-auto p-5">
				<SheetHeader>
					<SheetTitle>双速回测发射台</SheetTitle>
					<SheetDescription>
						切换 Track 1 向量化极速初筛（&lt;3s）或 Track 2 写实事件终验（平方根冲击 + ADV 上限）。
					</SheetDescription>
				</SheetHeader>

				<div className="mt-3 border-b border-(--border-subtle) pb-3">
					<SegmentedControl
						ariaLabel="双速回测轨道切换"
						value={trackMode}
						onValueChange={(next) => onTrackModeChange(next as "track1" | "track2")}
						options={trackOptions}
					/>
				</div>

				{trackMode === "track1" ? (
					<form
						className="mt-4 space-y-3 text-xs"
						onSubmit={(e) => {
							e.preventDefault();
							onSubmitFastScreen();
						}}
					>
						<label className="block space-y-1">
							<span className="text-(--text-secondary)">信号表达式</span>
							<textarea
								rows={2}
								value={fastExpression}
								onChange={(e) => onFastExpressionChange(e.target.value)}
								className="w-full rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-panel-base) p-2 font-mono text-xs"
							/>
						</label>
						<div className="grid grid-cols-2 gap-3">
							<div className="space-y-1">
								<span className="block text-(--text-secondary)">起始日</span>
								<DittoDateInput
									ariaLabel="初筛起始日"
									value={fastStartDate}
									onChange={onFastStartDateChange}
									className="w-full"
								/>
							</div>
							<div className="space-y-1">
								<span className="block text-(--text-secondary)">截止日</span>
								<DittoDateInput
									ariaLabel="初筛截止日"
									value={fastEndDate}
									max={maxEndDate ?? undefined}
									onChange={onFastEndDateChange}
									className="w-full"
								/>
							</div>
							<label className="space-y-1">
								<span className="text-(--text-secondary)">执行价模式</span>
								<select
									value={fastPriceMode}
									onChange={(e) => onFastPriceModeChange(e.target.value as "next_open" | "next_vwap" | "close")}
									className="h-8 w-full rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-panel-base) px-2"
								>
									<option value="next_open">次日开盘价</option>
									<option value="next_vwap">次日成交均价</option>
									<option value="close">当日收盘价</option>
								</select>
							</label>
							<label className="space-y-1">
								<span className="text-(--text-secondary)">调仓 / 资产</span>
								<div className="flex gap-1.5">
									<select
										aria-label="初筛资产类别"
										value={fastAssetClass}
										onChange={(e) => onFastAssetClassChange(e.target.value as "stock" | "etf")}
										className="h-8 flex-1 rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-panel-base) px-2"
									>
										<option value="etf">ETF</option>
										<option value="stock">A 股</option>
									</select>
									<select
										aria-label="初筛调仓频率"
										value={fastRebalanceFreq}
										onChange={(e) => onFastRebalanceFreqChange(e.target.value as "daily" | "weekly" | "monthly")}
										className="h-8 flex-1 rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-panel-base) px-2"
									>
										<option value="daily">日频</option>
										<option value="weekly">周频</option>
										<option value="monthly">月频</option>
									</select>
								</div>
							</label>
							<div className="space-y-1">
								<span className="block text-(--text-secondary)">平方根冲击系数 Y</span>
								<QuantNumberField
									ariaLabel="平方根冲击系数 Y"
									preset="custom"
									step={0.05}
									min={0}
									value={fastImpactY}
									onValueChange={(next) => onFastImpactYChange(next ?? 0)}
								/>
							</div>
							<div className="space-y-1">
								<span className="block text-(--text-secondary)">单日最大 ADV 参与率</span>
								<QuantNumberField
									ariaLabel="单日最大 ADV 参与率"
									preset="custom"
									step={0.01}
									min={0}
									max={1}
									value={fastMaxAdv}
									onValueChange={(next) => onFastMaxAdvChange(next ?? 0)}
								/>
							</div>
						</div>
						{errorText && (
							<p role="alert" className="border-l-2 border-(--status-danger-fg) pl-2.5 text-(--status-danger-fg)">
								Track 1 初筛失败：{errorText}
							</p>
						)}
						<div className="flex items-center gap-2 pt-2">
							<Button type="submit" size="sm" disabled={isPending} data-testid="track1-submit-btn">
								{isPending ? "向量化求解中…" : "运行 Track 1 极速初筛"}
							</Button>
							{isPending && (
								<Button type="button" size="sm" variant="outline" onClick={onCancelFastScreen}>
									立即取消
								</Button>
							)}
						</div>
					</form>
				) : open ? (
					createForm
				) : null}
			</SheetContent>
		</Sheet>
	);
}
