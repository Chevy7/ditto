import { spawnSync } from "node:child_process";
import {
	existsSync,
	mkdirSync,
	mkdtempSync,
	readdirSync,
	readFileSync,
	rmSync,
	statSync,
	symlinkSync,
	writeFileSync,
} from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, describe, expect, test } from "vitest";

const WEB_ROOT = path.resolve(import.meta.dirname, "..");
const GENERATOR_SCRIPT = path.join(WEB_ROOT, "scripts", "generate-route-tree.mjs");

const tempDirs = [];

function snapshotTree(rootDir) {
	const entries = [];
	function walk(current) {
		for (const entry of readdirSync(current, { withFileTypes: true })) {
			if (entry.name === "node_modules") continue;
			const full = path.join(current, entry.name);
			const rel = path.relative(rootDir, full);
			if (entry.isDirectory()) {
				entries.push([rel, "dir", null]);
				walk(full);
			} else {
				const st = statSync(full);
				entries.push([rel, readFileSync(full, "utf-8"), st.mtimeMs]);
			}
		}
	}
	walk(rootDir);
	entries.sort((a, b) => a[0].localeCompare(b[0]));
	return entries;
}

function makeFixtureApp() {
	const dir = mkdtempSync(path.join(os.tmpdir(), "ditto-route-check-"));
	tempDirs.push(dir);
	symlinkSync(path.join(WEB_ROOT, "node_modules"), path.join(dir, "node_modules"), "dir");
	mkdirSync(path.join(dir, "src", "routes"), { recursive: true });
	writeFileSync(
		path.join(dir, "src", "routes", "__root.tsx"),
		'import { createRootRoute, Outlet } from "@tanstack/react-router";\nexport const Route = createRootRoute({ component: Outlet });\n',
		"utf-8",
	);
	writeFileSync(
		path.join(dir, "src", "routes", "index.tsx"),
		'import { createFileRoute } from "@tanstack/react-router";\nexport const Route = createFileRoute("/")({ component: () => null });\n',
		"utf-8",
	);
	writeFileSync(
		path.join(dir, "src", "routes", "about.tsx"),
		'import { createFileRoute } from "@tanstack/react-router";\nexport const Route = createFileRoute("/about")({ component: () => null });\n',
		"utf-8",
	);
	const gen = spawnSync(process.execPath, [GENERATOR_SCRIPT], { cwd: dir, encoding: "utf-8" });
	expect(gen.status, gen.stdout + gen.stderr).toBe(0);
	rmSync(path.join(dir, ".tanstack"), { recursive: true, force: true });
	return dir;
}

function runCheck(cwd) {
	return spawnSync(process.execPath, [GENERATOR_SCRIPT, "--check"], { cwd, encoding: "utf-8" });
}

afterEach(() => {
	while (tempDirs.length > 0) {
		rmSync(tempDirs.pop(), { recursive: true, force: true });
	}
});

describe("generate-route-tree.mjs --check", () => {
	test("exits 0 on a clean route tree without writing files or .tanstack", () => {
		const app = makeFixtureApp();
		const before = snapshotTree(app);
		const res = runCheck(app);
		expect(res.status, res.stdout + res.stderr).toBe(0);
		expect(existsSync(path.join(app, ".tanstack"))).toBe(false);
		expect(snapshotTree(app)).toEqual(before);
	});

	test("exits 1 on mismatched createFileRoute('/stale') without mutating disk or creating .tanstack", () => {
		const app = makeFixtureApp();
		writeFileSync(
			path.join(app, "src", "routes", "about.tsx"),
			'import { createFileRoute } from "@tanstack/react-router";\nexport const Route = createFileRoute("/stale")({ component: () => null });\n',
			"utf-8",
		);
		const before = snapshotTree(app);
		const res = runCheck(app);
		expect(res.status).toBe(1);
		expect(existsSync(path.join(app, ".tanstack"))).toBe(false);
		expect(snapshotTree(app)).toEqual(before);
	});

	test("exits 1 on a 0-byte route file without scaffolding on disk or creating .tanstack", () => {
		const app = makeFixtureApp();
		writeFileSync(path.join(app, "src", "routes", "empty.tsx"), "", "utf-8");
		const before = snapshotTree(app);
		const res = runCheck(app);
		expect(res.status).toBe(1);
		expect(existsSync(path.join(app, ".tanstack"))).toBe(false);
		expect(snapshotTree(app)).toEqual(before);
	});

	test("exits 1 on stale or missing routeTree.gen.ts without writing disk or creating .tanstack", () => {
		const app = makeFixtureApp();
		const treePath = path.join(app, "src", "routeTree.gen.ts");
		writeFileSync(treePath, "// intentionally stale\n", "utf-8");
		const beforeStale = snapshotTree(app);
		const staleRes = runCheck(app);
		expect(staleRes.status).toBe(1);
		expect(existsSync(path.join(app, ".tanstack"))).toBe(false);
		expect(snapshotTree(app)).toEqual(beforeStale);

		rmSync(treePath);
		const beforeMissing = snapshotTree(app);
		const missingRes = runCheck(app);
		expect(missingRes.status).toBe(1);
		expect(existsSync(treePath)).toBe(false);
		expect(existsSync(path.join(app, ".tanstack"))).toBe(false);
		expect(snapshotTree(app)).toEqual(beforeMissing);
	});
});
