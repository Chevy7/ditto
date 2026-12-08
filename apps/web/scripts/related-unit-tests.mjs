/**
 * The unit test files that import the given source files, directly or not.
 *
 * dependency-cruiser resolves aliases the way TypeScript does and reports
 * every module's dependents, so this follows the graph the Web boundary
 * rules are enforced on. Returns null when a file is outside the graph.
 */
export function relatedUnitTests(modules, changed) {
	const dependents = new Map(modules.map((module) => [module.source, module.dependents ?? []]));
	const reached = new Set();
	const frontier = [...changed];
	for (const file of frontier) {
		if (!dependents.has(file)) return null;
		for (const dependent of dependents.get(file)) {
			if (reached.has(dependent)) continue;
			reached.add(dependent);
			frontier.push(dependent);
		}
	}
	return [...reached].filter((file) => /\.test\.tsx?$/.test(file)).sort();
}
