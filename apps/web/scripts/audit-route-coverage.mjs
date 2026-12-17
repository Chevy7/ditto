#!/usr/bin/env node

import { readdir, readFile } from "node:fs/promises";
import { join, relative, resolve } from "node:path";
import { auditRouteCoverage, normalizeRoute } from "./audit-route-coverage-core.mjs";

const ROOT = resolve(import.meta.dirname, "..");
const ROUTES_DIR = resolve(ROOT, "src/routes");

/**
 * Authoritative Workstation route inventory (V15 Stage N3B — 17 authoritative production routes,
 * adding /markets/calendar to the core 16-route workstation topology).
 * Retired routes from Phase 1A, Phase 2B, and Phase 3B are explicitly forbidden.
 */
const EXPECTED_PRODUCT_ROUTES = [
	"/",
	"/instruments/$id",
	"/markets",
	"/markets/calendar",
	"/markets/screener",
	"/markets/watchlist",
	"/portfolio/accounts",
	"/portfolio/review",
	"/portfolio/risk",
	"/portfolio/signals",
	"/research/backtests",
	"/research/backtests/$id",
	"/research/factors",
	"/research/strategies",
	"/research/strategies/$id",
	"/system",
	"/system/settings",
];

// Redirect-only aliases: never a page of their own.
const ALLOWED_NON_PRODUCT_ROUTES = ["/instruments", "/portfolio", "/research", "/settings"];

const RETIRED_ROUTES = [
	"/showcase",
	"/markets/a-shares",
	"/markets/industries",
	"/system/jobs",
	"/system/audit",
	"/system/agent",
	"/system/approvals",
	"/research/agent",
	"/research/cases",
	"/research/cases/$id",
	"/research/experiments",
	"/research/experiments/$id",
	"/research/experiments/new",
	"/research/factors/$id",
	"/research/node-descriptors",
	"/research/reviews",
	"/research/reviews/$id",
	"/research/strategies/$id/studio",
	"/research/universes",
	"/portfolio/manual",
	"/portfolio/model",
	"/portfolio/paper",
	"/portfolio/reviews",
	"/portfolio/transactions",
];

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
