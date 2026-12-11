/**
 * Extract Vitest `setupFiles` paths from `vitest.config.ts`.
 *
 * Returns null when `setupFiles` is declared in a form that cannot be read
 * statically so callers fail closed to the full `check-web` gate.
 */
export function parseVitestSetupFiles(source) {
	const files = [];
	for (const match of source.matchAll(/setupFiles\s*:\s*\[([^\]]*)\]/g)) {
		const entries = match[1]
			.split(",")
			.map((part) => part.trim())
			.filter(Boolean);
		for (const entry of entries) {
			const literal = /^["']([^"']+)["']$/.exec(entry);
			if (!literal) return null;
			files.push(literal[1].replace(/^\.\//, ""));
		}
	}
	if (/setupFiles\s*:/.test(source) && files.length === 0) return null;
	return files;
}

/**
 * The unit test files that import the given source files, directly or not.
 *
 * dependency-cruiser resolves aliases the way TypeScript does and reports
 * every module's dependents, so this follows the graph the Web boundary
 * rules are enforced on. Returns null when a file is outside the graph or
 * reaches a Vitest setupFile (which runs before every unit test).
 */
export function relatedUnitTests(modules, changed, setupFiles = []) {
	const dependents = new Map(modules.map((module) => [module.source, module.dependents ?? []]));
	const setup = new Set(setupFiles);
	const reached = new Set();
	const frontier = [...changed];
	for (const file of frontier) {
		if (!dependents.has(file)) return null;
		if (setup.has(file)) return null;
		for (const dependent of dependents.get(file)) {
			if (reached.has(dependent)) continue;
			reached.add(dependent);
			frontier.push(dependent);
		}
	}
	const touched = new Set([...changed, ...reached]);
	return [...touched].filter((file) => /\.(?:test\.tsx?|type-test\.ts)$/.test(file)).sort();
}
