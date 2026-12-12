import type { ReactNode } from "react";
import { GlobalCommandButton } from "./global-command-button";
import { ViewPreferencesMenu } from "./view-preferences-menu";

interface HeaderUtilityBarProps {
	readonly onOpenCommand?: (() => void) | undefined;
	readonly clockPill?: ReactNode;
}

/**
 * Permanent right-side header utility bar.
 * Contains strictly three real working controls:
 * 1) Executable ⌘K Command Palette trigger
 * 2) QueryClock & 4-Wave Health Pill (injected from workflows/app-shell)
 * 3) ViewPreferencesMenu (Graphite G theme, density, CN/Intl market color)
 */
export function HeaderUtilityBar({ onOpenCommand, clockPill }: HeaderUtilityBarProps) {
	return (
		<div className="flex flex-wrap items-center gap-2" data-slot="header-utility-bar">
			<GlobalCommandButton onOpenCommand={onOpenCommand} />
			{clockPill}
			<ViewPreferencesMenu />
		</div>
	);
}
