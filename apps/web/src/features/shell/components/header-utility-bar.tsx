import type { ReactNode } from "react";
import { useUIPreferences } from "../hooks/use-ui-preferences";
import { GlobalCommandButton } from "./global-command-button";
import { ViewPreferencesMenu } from "./view-preferences-menu";

interface HeaderUtilityBarProps {
	readonly onOpenCommand?: (() => void) | undefined;
	readonly clockPill?: ReactNode;
}

/**
 * V15 right-side 44px topbar utility cluster:
 * 1) 174px executable ⌘K search box
 * 2) QueryClock & 4-Wave Health Pill (injected from workflows/app-shell)
 * 3) Inline Mist / Carbon instant theme pair (T shortcut)
 * 4) ViewPreferencesMenu (density, CN/Intl market color, theme)
 */
export function HeaderUtilityBar({ onOpenCommand, clockPill }: HeaderUtilityBarProps) {
	const theme = useUIPreferences((state) => state.theme);
	const setTheme = useUIPreferences((state) => state.setTheme);

	return (
		<div className="flex shrink-0 items-center gap-2" data-slot="header-utility-bar">
			<GlobalCommandButton onOpenCommand={onOpenCommand} />
			{clockPill}
			<fieldset
				aria-label="主题切换"
				data-testid="shell-theme-pair"
				className="m-0 inline-flex items-center rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) p-0.5"
			>
				<button
					type="button"
					data-testid="theme-pair-mist"
					aria-pressed={theme === "mist"}
					title="冰川银雾 (T)"
					onClick={() => setTheme("mist")}
					className={[
						"h-[22px] rounded-(--radius-2) px-2 text-xs whitespace-nowrap transition-colors duration-(--duration-fast) ease-(--ease-detent)",
						theme === "mist"
							? "bg-(--action-primary-bg) font-semibold text-(--action-primary-fg)"
							: "font-medium text-(--text-tertiary) hover:text-(--text-primary)",
					].join(" ")}
				>
					银雾
				</button>
				<button
					type="button"
					data-testid="theme-pair-carbon"
					aria-pressed={theme === "carbon"}
					title="纯炭 (T)"
					onClick={() => setTheme("carbon")}
					className={[
						"h-[22px] rounded-(--radius-2) px-2 text-xs whitespace-nowrap transition-colors duration-(--duration-fast) ease-(--ease-detent)",
						theme === "carbon"
							? "bg-(--action-primary-bg) font-semibold text-(--action-primary-fg)"
							: "font-medium text-(--text-tertiary) hover:text-(--text-primary)",
					].join(" ")}
				>
					纯炭
				</button>
			</fieldset>
			<ViewPreferencesMenu />
		</div>
	);
}
