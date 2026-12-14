import { test, expect } from "bun:test";
import { mkdtempSync, mkdirSync, writeFileSync, readFileSync, rmSync, symlinkSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { checkWorkspace } from "../../dev/bun-workspace.mjs";

test("workspace checks reject stale locks and missing installed dependencies without writes", () => {
	const root = mkdtempSync(join(tmpdir(), "ditto-bun-check-"));
	try {
		const manifest = { name: "fixture", packageManager: `bun@${Bun.version}`, workspaces: [], devDependencies: { tool: "1.0.0" } };
		writeFileSync(join(root, "package.json"), JSON.stringify(manifest));
		const lock = { workspaces: { "": { devDependencies: {} } }, packages: { tool: ["tool@1.0.0", "", { dependencies: { child: "1.0.0" } }], child: ["child@1.0.0"] } };
		writeFileSync(join(root, "bun.lock"), JSON.stringify(lock));
		const before = readFileSync(join(root, "bun.lock"), "utf8");
		expect(() => checkWorkspace(root)).toThrow("bun.lock is stale");
		expect(readFileSync(join(root, "bun.lock"), "utf8")).toBe(before);
		lock.workspaces[""].devDependencies = { tool: "1.0.0" };
		writeFileSync(join(root, "bun.lock"), JSON.stringify(lock));
		expect(() => checkWorkspace(root)).toThrow();
		mkdirSync(join(root, "node_modules/tool"), { recursive: true });
		writeFileSync(join(root, "node_modules/tool/package.json"), '{"version":"1.0.0"}');
		expect(() => checkWorkspace(root)).toThrow("Missing installed dependency: child");
		mkdirSync(join(root, "node_modules/child"), { recursive: true });
		writeFileSync(join(root, "node_modules/child/package.json"), '{"version":"1.0.0"}');
		expect(() => checkWorkspace(root)).not.toThrow();
		rmSync(join(root, "bun.lock"));
		expect(() => checkWorkspace(root)).toThrow();
	} finally {
		rmSync(root, { recursive: true, force: true });
	}
});


test("parent node_modules cannot supply an unprepared worktree", () => {
	const parent = mkdtempSync(join(tmpdir(), "ditto-bun-parent-"));
	try {
		const root = join(parent, "worktree");
		mkdirSync(root);
		writeFileSync(join(root, "package.json"), JSON.stringify({ name: "fixture", packageManager: `bun@${Bun.version}`, workspaces: [], dependencies: { tool: "1.0.0" } }));
		writeFileSync(join(root, "bun.lock"), JSON.stringify({ workspaces: { "": { dependencies: { tool: "1.0.0" } } }, packages: { tool: ["tool@1.0.0"] } }));
		mkdirSync(join(parent, "node_modules/tool"), { recursive: true });
		writeFileSync(join(parent, "node_modules/tool/package.json"), '{"version":"1.0.0"}');
		expect(() => checkWorkspace(root)).toThrow("Missing installed dependency: tool");
		symlinkSync(join(parent, "node_modules"), join(root, "node_modules"), "junction");
		expect(() => checkWorkspace(root)).toThrow("escapes the current workspace");
	} finally {
		rmSync(parent, { recursive: true, force: true });
	}
});


test("npm alias dependencies validate against the resolved package name and version in bun.lock", () => {
	const root = mkdtempSync(join(tmpdir(), "ditto-bun-alias-"));
	try {
		writeFileSync(
			join(root, "package.json"),
			JSON.stringify({ name: "fixture", packageManager: `bun@${Bun.version}`, workspaces: [], devDependencies: { wrapper: "1.0.0" } }),
		);
		writeFileSync(
			join(root, "bun.lock"),
			JSON.stringify({
				workspaces: { "": { devDependencies: { wrapper: "1.0.0" } } },
				packages: {
					wrapper: ["wrapper@1.0.0", "", { dependencies: { "@scope/alias": "npm:real-pkg@^2" } }],
					"@scope/alias": ["real-pkg@2.1.0"],
				},
			}),
		);
		mkdirSync(join(root, "node_modules/wrapper"), { recursive: true });
		writeFileSync(join(root, "node_modules/wrapper/package.json"), '{"name":"wrapper","version":"1.0.0"}');
		mkdirSync(join(root, "node_modules/@scope/alias"), { recursive: true });
		writeFileSync(join(root, "node_modules/@scope/alias/package.json"), '{"name":"wrong-pkg","version":"2.1.0"}');
		expect(() => checkWorkspace(root)).toThrow("Installed @scope/alias differs from bun.lock");
		writeFileSync(join(root, "node_modules/@scope/alias/package.json"), '{"name":"real-pkg","version":"2.1.0"}');
		expect(() => checkWorkspace(root)).not.toThrow();
	} finally {
		rmSync(root, { recursive: true, force: true });
	}
});
