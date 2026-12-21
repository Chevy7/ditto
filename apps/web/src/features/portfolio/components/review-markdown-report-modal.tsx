import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { describeApiError } from "@/lib/api-error-text";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import { exportReviewMarkdownReport, reviewCockpitKeys } from "../api/review-cockpit";
import { triggerBlobDownload } from "../lib/download";

const SECTION_LABELS: Readonly<Record<string, string>> = {
	metadata: "周期元数据",
	cash_identity: "资金恒等式",
	alpha_waterfall: "8 步执行 Alpha 瀑布",
	brinson_and_style: "Brinson + 6 风格归因",
	intraday_tca: "日内 TCA 时段统计",
	tag_expectancy: "纪律标签期望",
	live_backtest_drift: "实盘漂移摘要",
	action_checklist: "下周复查清单",
};

export interface ReviewMarkdownReportModalProps {
	readonly accountId: string;
	readonly startDate: string;
	readonly endDate: string;
	readonly paperAccountId?: string | undefined;
	readonly strategyId?: string | undefined;
	readonly benchmarkIndexCode?: string | undefined;
	readonly onClose: () => void;
}

/**
 * Lazy-loaded Structured Markdown Periodic Review Report Preview Modal:
 * Calls GET /api/v1/portfolio/review/report-markdown, displays formatted preview,
 * supports copy-to-clipboard and .md file download.
 */
export function ReviewMarkdownReportModal({
	accountId,
	startDate,
	endDate,
	paperAccountId,
	strategyId,
	benchmarkIndexCode,
	onClose,
}: ReviewMarkdownReportModalProps) {
	const [copied, setCopied] = useState(false);

	const reportQuery = useQuery({
		queryKey: reviewCockpitKeys.markdownReport({
			accountId,
			startDate,
			endDate,
			paperAccountId,
			strategyId,
			benchmarkIndexCode,
		}),
		queryFn: ({ signal }) =>
			exportReviewMarkdownReport(
				{
					accountId,
					startDate,
					endDate,
					paperAccountId,
					strategyId,
					benchmarkIndexCode,
				},
				signal,
			),
		retry: false,
	});

	// Modal priority: Escape closes this dialog first, and nothing behind it unwinds with it.
	useEffect(() => {
		return attachGlobalShortcuts({
			priority: "modal",
			onEscape: () => {
				onClose();
				return true;
			},
		});
	}, [onClose]);

	async function handleCopy(): Promise<void> {
		const text = reportQuery.data?.markdown;
		if (!text) return;
		try {
			await navigator.clipboard?.writeText(text);
			setCopied(true);
		} catch {
			setCopied(false);
		}
	}

	function handleDownload(): void {
		const report = reportQuery.data;
		if (!report) return;
		triggerBlobDownload(report.filename, new Blob([report.markdown], { type: "text/markdown;charset=utf-8" }));
	}

	return (
		<div
			role="dialog"
			aria-modal="true"
			aria-label="结构化周期复盘报告预览"
			data-testid="review-markdown-report-modal"
			className="fixed inset-0 z-50 flex items-center justify-center bg-(--color-surface-canvas)/80 p-4"
		>
			<div className="flex max-h-[85vh] w-full max-w-4xl flex-col rounded-(--radius-lg) border border-(--color-border) bg-(--color-surface-1) shadow-lg">
				<header className="flex flex-wrap items-center justify-between gap-2 border-b border-(--color-border-subtle) px-4 py-3">
					<div>
						<h2 className="text-sm font-semibold text-(--color-foreground)">结构化周期复盘报告（Markdown 归档）</h2>
						<p className="mt-0.5 font-data text-xs text-(--color-foreground-secondary)">
							{reportQuery.data?.filename ?? `ditto-periodic-review-${accountId}-${startDate}-${endDate}.md`}
						</p>
					</div>
					<div className="flex flex-wrap items-center gap-2">
						<Button
							type="button"
							size="sm"
							variant="secondary"
							data-testid="review-markdown-copy-btn"
							disabled={!reportQuery.data}
							onClick={() => void handleCopy()}
						>
							{copied ? "已复制到剪贴板" : "复制 Markdown"}
						</Button>
						<Button
							type="button"
							size="sm"
							variant="default"
							data-testid="review-markdown-download-btn"
							disabled={!reportQuery.data}
							onClick={handleDownload}
						>
							下载 .md 文件
						</Button>
						<Button type="button" size="sm" variant="outline" aria-label="关闭报告预览" onClick={onClose}>
							关闭
						</Button>
					</div>
				</header>

				<div className="flex-1 overflow-y-auto p-4 space-y-3 text-xs">
					{reportQuery.isLoading ? (
						<p className="py-8 text-center text-(--color-foreground-secondary)">正在生成完整周期复盘 Markdown 报告…</p>
					) : reportQuery.isError || !reportQuery.data ? (
						<p
							role="alert"
							className="rounded-(--radius-sm) border border-(--risk-critical-fg)/40 bg-(--risk-critical-bg) p-3 text-(--risk-critical-fg)"
						>
							Markdown 复盘报告生成失败：{describeApiError(reportQuery.error)}
						</p>
					) : (
						<>
							{reportQuery.data.sections_included.length > 0 && (
								<div className="flex flex-wrap items-center gap-1.5">
									<span className="text-(--color-foreground-secondary)">包含章节：</span>
									{reportQuery.data.sections_included.map((sec) => (
										<span
											key={sec}
											className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-2 py-0.5 text-(--color-foreground)"
										>
											{SECTION_LABELS[sec] ?? sec}
										</span>
									))}
								</div>
							)}
							<pre
								data-testid="review-markdown-report-content"
								className="max-h-[58vh] overflow-auto whitespace-pre-wrap rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) p-3 font-data text-xs leading-relaxed text-(--color-foreground)"
							>
								{reportQuery.data.markdown}
							</pre>
						</>
					)}
				</div>
			</div>
		</div>
	);
}
