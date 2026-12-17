export interface DittoDslCompletionOption {
	readonly kind: "field" | "operator";
	readonly insertText: string;
	readonly label: string;
	readonly detail: string;
	readonly meta: string;
}

export interface DittoDslDiagnostic {
	readonly line: number;
	readonly column: number;
	readonly message: string;
}

export interface DittoDslEditorHandle {
	readonly insertAtCursor: (snippet: string) => void;
	readonly focus: () => void;
}
