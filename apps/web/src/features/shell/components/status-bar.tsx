import { QueryClientContext, useQuery } from "@tanstack/react-query";
import { useContext, useSyncExternalStore } from "react";
import { verifyBackendCompatibility } from "@/api/bootstrap";
import { CompatibilityError } from "@/api/compatibility";
import { isMockRuntime } from "@/api/runtime-config";
import { useQueryClockStore } from "@/entities/query-clock";
import { getStatusHint, subscribeStatusHint } from "@/lib/status-hint-bus";
import { useUIPreferences } from "../stores/ui-preferences-store";

function formatTime(date: Date): string {
	return date.toLocaleString("zh-CN", { hour12: false });
}

interface StatusBarViewProps {
	readonly label: string;
	readonly dotClass: string;
	readonly canRetry: boolean;
	readonly isFetching: boolean;
	readonly onRetry?: () => void;
}

function StatusBarView({ label, dotClass, canRetry, isFetching, onRetry }: StatusBarViewProps) {
	const theme = useUIPreferences((state) => state.theme);
	const marketRegion = useUIPreferences((state) => state.marketRegion);
	const contextualHint = useSyncExternalStore(subscribeStatusHint, getStatusHint, () => null);
	const themeBadge = `Ditto · ${theme === "mist" ? "银雾" : "纯炭"}${marketRegion === "intl" ? " · 国际色" : ""}`;

	return (
		<div
			data-slot="status-bar"
			role="status"
			aria-label="系统状态"
			className="col-start-2 row-start-3 flex h-(--height-status-bar) shrink-0 items-center gap-3 border-t border-(--border-subtle) bg-(--surface-chrome) px-4 text-xs text-(--text-tertiary)"
		>
			<span aria-hidden="true" className={`inline-block h-1.5 w-1.5 shrink-0 rounded-full ${dotClass}`} />
			<span className="truncate">{label}</span>
			<span data-testid="status-bar-shortcut-hint" className="hidden text-(--text-tertiary) md:inline">
				{contextualHint ?? "T 主题 · ? 快捷键 · Esc 逐层退回"}
			</span>
			<span className="flex-1" />
			{canRetry && onRetry && (
				<button
					type="button"
					aria-label="检查 API 连接"
					aria-disabled={isFetching}
					onClick={() => {
						if (!isFetching) onRetry();
					}}
					className="rounded-(--radius-2) px-1.5 text-(--text-secondary) transition-colors duration-(--duration-fast) hover:text-(--text-primary) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
				>
					重新检查
				</button>
			)}
			<span data-testid="status-bar-theme-badge" className="shrink-0 font-data text-(--text-secondary)">
				{themeBadge}
			</span>
		</div>
	);
}

function StatusBarWithQuery() {
	const mock = isMockRuntime();
	const clockMode = useQueryClockStore((state) => state.mode);
	const connection = useQuery({
		queryKey: ["shell", "api-connection"],
		queryFn: () => verifyBackendCompatibility({ release: import.meta.env.PROD }),
		enabled: !mock,
		retry: false,
		networkMode: "always",
		staleTime: 0,
		refetchInterval: 30_000,
		refetchOnWindowFocus: true,
		refetchOnReconnect: true,
	});

	const versionMismatchBanner = connection.data?.versionMismatch ? connection.data.bannerMessage : null;
	const label = mock
		? "样例模式 · 未检查 API"
		: connection.isFetching
			? "正在检查 API"
			: connection.isError
				? connection.error instanceof CompatibilityError
					? "API 兼容性检查未通过"
					: "API 连接失败"
				: versionMismatchBanner
					? versionMismatchBanner
					: connection.isSuccess
						? `API 最近检查通过 · ${formatTime(new Date(connection.dataUpdatedAt))} 本地时间`
						: "API 尚未检查";

	const dotClass =
		clockMode === "historical" || versionMismatchBanner
			? "bg-(--status-warn-fg)"
			: !mock && connection.isError
				? "bg-(--status-danger-fg)"
				: "bg-(--status-ok-fg)";

	return (
		<StatusBarView
			label={label}
			dotClass={dotClass}
			canRetry={!mock}
			isFetching={connection.isFetching}
			onRetry={() => {
				void connection.refetch();
			}}
		/>
	);
}

/**
 * StatusBar — V15 unified 28px global shell status bar (`grid-row: 3; grid-column: 2`).
 * Mounted once inside WorkspaceShell (never fixed-positioned or duplicated per page).
 */
export function StatusBar() {
	const queryClient = useContext(QueryClientContext);
	if (!queryClient) {
		return (
			<StatusBarView label="样例模式 · 未检查 API" dotClass="bg-(--status-ok-fg)" canRetry={false} isFetching={false} />
		);
	}
	return <StatusBarWithQuery />;
}
