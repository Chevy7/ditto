#!/usr/bin/env node

import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

/**
 * Extract Vitest `setupFiles` paths from `vitest.config.ts`.
 *
 * Returns null when `setupFiles` is declared in a form that cannot be read
 * statically so callers fail closed to the full `check-web` gate.
 */
export function parseVitestSetupFiles(source) {
	const declaredCount = [...source.matchAll(/setupFiles\s*:/g)].length;
	const files = [];
	let matchedArrays = 0;
	for (const match of source.matchAll(/setupFiles\s*:\s*\[([^\]]*)\]/g)) {
		matchedArrays++;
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
	if (declaredCount !== matchedArrays) return null;
	if (declaredCount > 0 && files.length === 0) return null;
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

export function validateCruiseResult(result) {
	const swc = result.summary?.environment?.transpilersFound?.find((t) => t.name === "swc");
	const violations = (result.summary?.violations ?? []).filter((v) => v.rule?.severity === "error");
	const issues = result.summary?.environment?.issues ?? [];
	const errors = [];
	for (const v of violations) errors.push(`${v.rule.name}: ${v.from} -> ${v.to}`);
	if ((result.summary?.totalCruised ?? 0) === 0) errors.push("dependency-cruiser cruised 0 modules");
	if (!swc?.available || !String(swc.currentVersion ?? "").startsWith("@swc/core@")) {
		errors.push("dependency-cruiser did not load SWC");
	}
	for (const issue of issues) errors.push(`environment issue: ${issue.message ?? JSON.stringify(issue)}`);
	return { ok: errors.length === 0, errors, swc };
}

function runCli() {
	const webRoot = path.resolve(import.meta.dirname, "..");
	const depcruise = path.join(webRoot, "node_modules/dependency-cruiser/bin/dependency-cruiser.mjs");
	const cruise = spawnSync(
		process.execPath,
		[depcruise, "--config", "dependency-cruiser.config.mjs", "--output-type", "json", "src"],
		{ cwd: webRoot, encoding: "utf8", maxBuffer: 16 * 1024 * 1024 },
	);
	let result;
	try {
		result = JSON.parse(cruise.stdout ?? "");
	} catch {
		const raw = `${cruise.stdout ?? ""}${cruise.stderr ?? ""}`.trim();
		process.stderr.write(`${raw}\n`);
		process.exit(1);
	}
	const check = validateCruiseResult(result);
	if (!check.ok) {
		for (const err of check.errors) process.stderr.write(`${err}\n`);
		process.exit(1);
	}
	if (process.argv[2] === "--check") {
		process.stdout.write(
			`dependency-cruiser checked ${result.summary.totalCruised} modules with ${check.swc.currentVersion}.\n`,
		);
		return;
	}
	const changed = process.argv[2] === "--related" ? process.argv.slice(3) : process.argv.slice(2);
	let setupFiles = null;
	try {
		setupFiles = parseVitestSetupFiles(readFileSync(path.join(webRoot, "vitest.config.ts"), "utf8"));
	} catch {
		setupFiles = null;
	}
	if (setupFiles === null) {
		process.stderr.write("cannot statically read vitest setupFiles\n");
		process.exit(3);
	}
	const related = relatedUnitTests(result.modules, changed, setupFiles);
	if (related === null) {
		process.stderr.write("a changed file is outside the dependency graph or reaches vitest setupFiles\n");
		process.exit(3);
	}
	process.stdout.write(`${related.join("\n")}\n`);
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
	runCli();
}
