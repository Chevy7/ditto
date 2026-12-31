import type { KeyboardEvent } from "react";

// On macOS the native popup can consume arrows without committing a selection.
// Keep modified keys for native menus and assistive technology.
export function stepSelect(event: KeyboardEvent<HTMLSelectElement>, select: (id: string) => void) {
	if (
		event.defaultPrevented ||
		event.altKey ||
		event.metaKey ||
		event.ctrlKey ||
		event.shiftKey ||
		event.nativeEvent.isComposing ||
		event.nativeEvent.keyCode === 229
	)
		return;
	if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
	event.preventDefault();
	const control = event.currentTarget;
	const step = event.key === "ArrowDown" ? 1 : -1;
	for (let i = control.selectedIndex + step; i >= 0 && i < control.options.length; i += step) {
		const option = control.options.item(i);
		if (option && !option.matches(":disabled")) {
			select(option.value);
			return;
		}
	}
}
