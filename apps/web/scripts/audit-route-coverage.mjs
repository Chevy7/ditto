#!/usr/bin/env node

import { readdir, readFile } from "node:fs/promises";
import { join, relative, resolve } from "node:path";
import { auditRouteCoverage, normalizeRoute } from "./audit-route-coverage-core.mjs";

const ROOT = resolve(import.meta.dirname, "..");
const ROUTES_DIR = resolve(ROOT, "src/routes");
const ROUTE_MANIFEST_PATH = resolve(ROOT, "src/config/route-manifest.json");

/**
 * Single-source authoritative Workstation route inventory (17 production routes).
 * Shared across audit-route-coverage, Vitest heading-structure tests, and Playwright E2E suites.
 */
const manifest = JSON.parse(await readFile(ROUTE_MANIFEST_PATH, "utf-8"));
const EXPECTED_PRODUCT_ROUTES = manifest.productRoutes.map((entry) => entry.id);
const ALLOWED_NON_PRODUCT_ROUTES = manifest.allowedNonProductRoutes;
const RETIRED_ROUTES = manifest.retiredRoutes;

const ROUTE_CALL_PATTERN = /createFileRoute\(\s*["'`]([^"'`]+)["'`]\s*\)/g;

async function collectRouteFiles(directory) {
	const entries = await readdir(directory, { withFileTypes: true });
	const files = [];

	for (const entry of entries) {
		const path = join(directory, entry.name);
		if (entry.isDirectory()) {
			files.push(...(await collectRouteFiles(path)));
			continue;
		}

		if (entry.isFile() && path.endsWith(".tsx")) {
			files.push(path);
		}
	}

	return files;
}

async function readActualRoutes() {
	const files = await collectRouteFiles(ROUTES_DIR);
	const routes = [];

	for (const file of files) {
		const source = await readFile(file, "utf-8");

		for (const match of source.matchAll(ROUTE_CALL_PATTERN)) {
			const route = normalizeRoute(match[1]);
			routes.push({
				file: relative(ROOT, file),
				route,
			});
		}
	}

	return routes.sort((left, right) => left.route.localeCompare(right.route));
}

function groupByRoute(entries) {
	const groups = new Map();

	for (const entry of entries) {
		const group = groups.get(entry.route) ?? [];
		group.push(entry.file);
		groups.set(entry.route, group);
	}

	return groups;
}

function formatRouteList(title, routes) {
	if (routes.length === 0) {
		return [];
	}

	return [title, ...routes.map((route) => `  - ${route}`)];
}

const actualEntries = await readActualRoutes();
const actualRouteGroups = groupByRoute(actualEntries);
const actualRoutes = [...actualRouteGroups.keys()].sort();
const { missingRoutes, unexpectedRoutes, retiredRoutesPresent } = auditRouteCoverage({
	expectedRoutes: EXPECTED_PRODUCT_ROUTES,
	actualRoutes,
	allowedNonProductRoutes: ALLOWED_NON_PRODUCT_ROUTES,
	retiredRoutes: RETIRED_ROUTES,
});
const failures = [
	...formatRouteList("Missing IA routes:", missingRoutes),
	...formatRouteList("Unexpected product routes:", unexpectedRoutes),
	...formatRouteList("Retired routes must remain deleted:", retiredRoutesPresent),
];

if (failures.length > 0) {
	console.error("[audit:routes] Route coverage drift detected.");
	console.error(failures.join("\n"));
	process.exit(1);
}

console.log(`[audit:routes] ${EXPECTED_PRODUCT_ROUTES.length} authoritative product routes verified.`);
