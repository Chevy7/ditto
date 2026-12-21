/**
 * Tiny shared event bus so `WorkspaceSplitLayout` panes can broadcast contextual
 * keyboard shortcut hints to the 28px global `StatusBar` without any FSD layer inversion.
 */

type Listener = (hint: string | null) => void;

const listeners = new Set<Listener>();
let currentHint: string | null = null;

export function publishStatusHint(hint: string | null): void {
	if (currentHint === hint) return;
	currentHint = hint;
	for (const listener of listeners) {
		listener(currentHint);
	}
}

export function getStatusHint(): string | null {
	return currentHint;
}

export function subscribeStatusHint(listener: Listener): () => void {
	listeners.add(listener);
	return () => {
		listeners.delete(listener);
	};
}
