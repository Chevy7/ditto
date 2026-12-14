#!/usr/bin/env bun

import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { parseVitestSetupFiles, relatedUnitTests } from "./related-unit-tests.mjs";

const WEB_ROOT = path.resolve(import.meta.dir, "..");
const REPOSITORY_ROOT = path.resolve(WEB_ROOT, "..", "..");
const dependencyCruiser = path.join(WEB_ROOT, "node_modules/dependency-cruiser/bin/dependency-cruiser.mjs");
const nodeRuntimeUrl = pathToFileURL(path.join(REPOSITORY_ROOT, "tooling/dev/node-runtime.mjs")).href;
const swcLoaderUrl = pathToFileURL(path.join(WEB_ROOT, "scripts/dependency-cruiser-swc-loader.mjs")).href;

const cruise = spawnSync(
	"node",
	[
		"--import",
		nodeRuntimeUrl,
		"--import",
		swcLoaderUrl,
		dependencyCruiser,
		"--config",
		"dependency-cruiser.config.mjs",
		"--output-type",
		"json",
		"src",
	],
	{
		cwd: WEB_ROOT,
		encoding: "utf8",
		env: {
			...process.env,
			NODE_PATH: [path.join(WEB_ROOT, "node_modules"), process.env.NODE_PATH].filter(Boolean).join(path.delimiter),
		},
		maxBuffer: 16 * 1024 * 1024,
	},
);

const errors = [];
let cruiseResult;
if (cruise.error) {
	errors.push(`dependency-cruiser failed to start: ${cruise.error.message}`);
} else {
	try {
		cruiseResult = JSON.parse(cruise.stdout);
	} catch {
		const output = `${cruise.stdout ?? ""}${cruise.stderr ?? ""}`.trim();
		errors.push(output || `dependency-cruiser exited with status ${cruise.status ?? "unknown"}`);
	}

	if (cruiseResult) {
		if ((cruiseResult.summary?.totalCruised ?? 0) === 0) {
			errors.push("dependency-cruiser did not analyze any source modules");
		}
		const swc = cruiseResult.summary?.environment?.transpilersFound?.find((transpiler) => transpiler.name === "swc");
		if (!swc?.available || typeof swc.currentVersion !== "string" || !swc.currentVersion.startsWith("@swc/core@")) {
			errors.push(
				`dependency-cruiser did not load the SWC parser (available=${String(swc?.available)}, version=${String(swc?.currentVersion)})`,
			);
		}
		for (const issue of cruiseResult.summary?.environment?.issues ?? []) {
			errors.push(`dependency-cruiser environment issue: ${issue.name ?? JSON.stringify(issue)}`);
		}
		for (const violation of cruiseResult.summary?.violations ?? []) {
			if (violation.rule?.severity !== "error") continue;
			errors.push(`${violation.rule.name}: ${violation.from} -> ${violation.to}`);
		}
	}
}

if (errors.length > 0) {
	process.stderr.write(`${errors.join("\n")}\n`);
	process.exit(1);
}
// `--related <source files>` names the unit tests that import the files; the
// local verification ladder runs just those (ADR 0011).
if (process.argv[2] === "--related") {
	let setupFiles = null;
	try {
		setupFiles = parseVitestSetupFiles(readFileSync(path.join(WEB_ROOT, "vitest.config.ts"), "utf8"));
	} catch {
		setupFiles = null;
	}
	if (setupFiles === null) {
		process.stderr.write("cannot statically read vitest setupFiles\n");
		process.exit(3);
	}
	const related = relatedUnitTests(cruiseResult.modules, process.argv.slice(3), setupFiles);
	if (related === null) {
		process.stderr.write("a changed file is outside the dependency graph or reaches vitest setupFiles\n");
		process.exit(3);
	}
	process.stdout.write(`${related.join("\n")}\n`);
	process.exit(0);
}
process.stdout.write("Dependency cruise passed.\n");
