import { useState } from "react";
import { ErrorBoundary as ReactErrorBoundary } from "react-error-boundary";
import { diagnosticText, type Operation, operationLabels } from "@/api/operation-result";
import { cn } from "@/lib/utils";

// ── ErrorState ──────────────────────────────────────────────

/** Fall back to selectable text if clipboard access is denied. */
function ActionDiagnostic({ operation, error }: { readonly operation: Operation; readonly error: unknown }) {
	const [receipt, setReceipt] = useState<{ source: unknown; text: string; copied: boolean } | null>(null);
	const label = operationLabels[operation];
	const current = receipt?.source === error ? receipt : null;
	async function copy() {
		const text = diagnosticText(operation, error);
		try {
			await navigator.clipboard.writeText(text);
			setReceipt({ source: error, text, copied: true });
		} catch {
			setReceipt({ source: error, text, copied: false });
		}
	}
	return (
		<span className="inline-flex max-w-full flex-wrap items-center gap-2 text-xs">
			<button
				type="button"
				aria-label={`复制${label}诊断`}
				className="underline underline-offset-2"
				onClick={() => void copy()}
			>
				复制诊断
			</button>
			<span aria-live="polite">{current ? (current.copied ? "已复制诊断" : "请手动复制诊断") : ""}</span>
			{current && !current.copied && (
				<textarea
					readOnly
					aria-label={`${label}诊断信息`}
					className="select-all break-all"
					value={current.text}
					onFocus={(event) => event.currentTarget.select()}
				/>
			)}
		</span>
	);
}
interface ErrorStateProps {
	readonly title?: string | undefined;
	readonly description?: string | undefined;
	readonly onRetry?: (() => void) | undefined;
	readonly className?: string | undefined;
}

function ErrorState({ title = "加载失败", description, onRetry, className }: ErrorStateProps) {
	return (
		<div
			data-slot="error-state"
			className={cn("flex flex-col items-center justify-center gap-3 py-8 text-center", className)}
		>
			<span
				data-testid="error-state-icon"
				className={cn("flex items-center justify-center w-10 h-10 rounded-full", "bg-(--color-led-error)/10")}
			>
				<svg
					width="20"
					height="20"
					viewBox="0 0 20 20"
					fill="none"
					className="text-(--color-led-error)"
					aria-hidden="true"
					focusable="false"
				>
					<path
						d="M10 6v5m0 3v.01M19 10a9 9 0 11-18 0 9 9 0 0118 0z"
						stroke="currentColor"
						strokeWidth="1.5"
						strokeLinecap="round"
						strokeLinejoin="round"
					/>
				</svg>
			</span>

			<div className="flex flex-col gap-1">
				<span className="text-[--text-md] font-medium text-(--color-foreground)">{title}</span>
				{description && (
					<span data-testid="error-state-description" className="text-[--text-sm] text-(--color-foreground-tertiary)">
						{description}
					</span>
				)}
			</div>

			{onRetry && (
				<button
					type="button"
					onClick={onRetry}
					className={cn(
						"mt-1 rounded-md px-3 py-1.5 text-[--text-sm] font-medium",
						"bg-(--color-led-error)/10 text-(--color-led-error)",
						"transition-colors hover:bg-(--color-led-error)/20",
						"focus-visible:outline-2 focus-visible:outline-(--border-focus) focus-visible:outline-offset-2",
					)}
				>
					重试
				</button>
			)}
		</div>
	);
}

// ── DittoErrorBoundary ──────────────────────────────────────

interface DittoErrorBoundaryProps {
	readonly children: React.ReactNode;
	readonly fallbackProps?: Omit<ErrorStateProps, "className">;
	readonly className?: string;
}

function DittoErrorBoundary({ children, fallbackProps, className }: DittoErrorBoundaryProps) {
	return (
		<ReactErrorBoundary
			fallbackRender={({ resetErrorBoundary }) => (
				<ErrorState {...fallbackProps} onRetry={fallbackProps?.onRetry ?? resetErrorBoundary} className={className} />
			)}
		>
			{children}
		</ReactErrorBoundary>
	);
}

export { ActionDiagnostic, DittoErrorBoundary, ErrorState };
