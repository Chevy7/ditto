import type { ConsoleMessage, Page } from "@playwright/test";

export function requiredEnvironment(name: string): string {
	const value = process.env[name]?.trim();
	if (!value) throw new Error(`${name} is required`);
	return value;
}

export function captureBrowserErrors(
	page: Page,
	ignoreConsoleError?: (message: ConsoleMessage) => boolean,
): string[] {
	const errors: string[] = [];
	page.on("pageerror", (error) => errors.push(error.message));
	page.on("console", (message) => {
		if (message.type() !== "error") return;
		if (ignoreConsoleError?.(message)) return;
		errors.push(message.text());
	});
	return errors;
}
