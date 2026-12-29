import { Link } from "@tanstack/react-router";
import { DittoIcon } from "@/components/ui/ditto-icon";
import { useQueryClockStore } from "@/entities/query-clock";
import { readDataHealthOutlook, useSystemDataHealth } from "@/features/system";

function formatLastChecked(tsMs: number): string | null {
	if (!Number.isFinite(tsMs) || tsMs <= 0) return null;
	try {
		return new Intl.DateTimeFormat("zh-CN", {
			timeZone: "Asia/Shanghai",
			month: "2-digit",
			day: "2-digit",
			hour: "2-digit",
			minute: "2-digit",
			second: "2-digit",
			hour12: false,
		}).format(new Date(tsMs));
	} catch {
		return new Date(tsMs + 8 * 60 * 60 * 1000).toISOString().slice(11, 19);
	}
}

/**
 * "N 条警示" capsule of the V15 top bar: every data-readiness issue the system reports as
 * anything but ready, linking to /system where each of them is handled. It stays silent
 * while the system is healthy and exposes `dataUpdatedAt` ("上次核对时间", `local-206` B11).
 */
export function SystemAlertCapsule() {
	const live = useQueryClockStore((state) => state.mode === "live");
	return live ? <LiveSystemAlert /> : null;
}

function LiveSystemAlert() {
	const health = useSystemDataHealth({ refetchOnMount: "always" });
	if (!health.isFetchedAfterMount) return null;
	const outlook = health.data ? readDataHealthOutlook(health.data) : undefined;
	if (health.isPending || (health.isSuccess && outlook?.tone === "healthy")) return null;
	const critical = health.isError || outlook?.tone === "critical";
	const label = health.isError
		? "系统状态读取失败"
		: outlook && outlook.issueCount > 0
			? `系统 ${outlook.issueCount} 条警示 · 数据用途未就绪`
			: outlook?.intradaySourceOpen
				? "盘中主源熔断"
				: "系统状态异常";
	const lastChecked = formatLastChecked(health.dataUpdatedAt);
	const titleText = lastChecked ? `${label} · 上次核对时间：${lastChecked}` : `${label}，前往系统页处理`;
	return (
		<Link
			to="/system"
			data-testid="system-alert-capsule"
			title={titleText}
			aria-label={`${label}，前往系统页处理`}
			className={`inline-flex h-8 items-center gap-1.5 rounded-md border px-2.5 font-tabular text-sm font-medium transition-colors focus-visible:outline-2 focus-visible:outline-(--border-focus) ${
				critical
					? "border-(--color-risk-critical-fg)/60 bg-(--color-risk-critical-bg) text-(--color-risk-critical-fg)"
					: "border-(--color-risk-warning-fg)/60 bg-(--color-risk-warning-bg) text-(--color-risk-warning-fg)"
			}`}
		>
			<DittoIcon name="warning" size={13} />
			{label}
		</Link>
	);
}
