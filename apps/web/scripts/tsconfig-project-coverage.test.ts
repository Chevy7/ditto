import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, relative, resolve } from "node:path";
import { describe, expect, it } from "vitest";

const webRoot = resolve(import.meta.dirname, "..");
const workspaceRoot = resolve(webRoot, "../..");
const solutionConfigPath = resolve(webRoot, "tsconfig.json");
const baseConfigPath = resolve(webRoot, "tsconfig.base.json");
const tscBin = resolve(webRoot, "node_modules/typescript/bin/tsc");
const nodeRuntime = resolve(workspaceRoot, "tooling/dev/node-runtime.mjs");

const REQUIRED_STRICT_OPTIONS = {
	erasableSyntaxOnly: true,
	exactOptionalPropertyTypes: true,
	noPropertyAccessFromIndexSignature: true,
	noUncheckedIndexedAccess: true,
	strict: true,
} as const;

interface ShowConfigOutput {
	compilerOptions?: Record<string, unknown>;
	files?: unknown;
}

interface ReferencedProject {
	configPath: string;
	compilerOptions: Record<string, unknown>;
	files: readonly string[];
}

function readConfig(configPath: string): Record<string, unknown> {
	const parsed: unknown = JSON.parse(readFileSync(configPath, "utf8"));
	if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
		throw new Error(`Expected JSON object in ${configPath}`);
	}
	return parsed as Record<string, unknown>;
}

function resolveReferencedConfig(referencePath: string): string {
	const candidate = resolve(dirname(solutionConfigPath), referencePath);
	return existsSync(candidate) && candidate.endsWith(".json")
		? candidate
		: resolve(candidate, "tsconfig.json");
}

function showConfig(configPath: string): ShowConfigOutput {
	const result = spawnSync(
		"node",
		["--import", nodeRuntime, tscBin, "-p", configPath, "--showConfig"],
		{
			cwd: dirname(configPath),
			encoding: "utf8",
		},
	);
	if (result.error) {
		throw new Error(`Failed to run tsc --showConfig for ${configPath}: ${result.error.message}`);
	}
	if (result.status !== 0) {
		throw new Error(
			`tsc --showConfig failed for ${configPath} (exit ${String(result.status)}):\n${result.stdout}\n${result.stderr}`,
		);
	}
	const parsed: unknown = JSON.parse(result.stdout);
	if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
		throw new Error(`Unexpected --showConfig output for ${configPath}`);
	}
	return parsed as ShowConfigOutput;
}

function loadReferencedProjects(): readonly ReferencedProject[] {
	const solution = readConfig(solutionConfigPath);
	const references = solution["references"];
	if (!Array.isArray(references)) {
		throw new Error("apps/web/tsconfig.json must declare project references");
	}

	const projects: ReferencedProject[] = [];
	for (const reference of references) {
		if (
			typeof reference !== "object" ||
			reference === null ||
			!("path" in reference) ||
			typeof reference.path !== "string"
		) {
			throw new Error("every TypeScript project reference must declare a path");
		}
		const configPath = resolveReferencedConfig(reference.path);
		const configDir = dirname(configPath);
		const resolved = showConfig(configPath);
		const rawFiles = resolved.files;
		if (!Array.isArray(rawFiles) || !rawFiles.every((item): item is string => typeof item === "string")) {
			throw new Error(`tsc --showConfig did not return a string files array for ${configPath}`);
		}
		projects.push({
			configPath,
			compilerOptions: resolved.compilerOptions ?? {},
			files: rawFiles.map((fileName) => resolve(configDir, fileName)),
		});
	}
	return projects;
}

function collectTypeScriptFiles(rootDir: string): string[] {
	return readdirSync(rootDir, { recursive: true, withFileTypes: true })
		.filter((entry) => entry.isFile() && entry.name.endsWith(".ts"))
		.map((entry) => resolve(entry.parentPath, entry.name))
		.sort();
}

const SYNTHETIC_STRICT_PROBES: ReadonlyArray<readonly [string, string]> = [
	[
		"exactOptionalPropertyTypes",
		'interface Opt { label?: string }\nexport const badOpt: Opt = { label: undefined };\n',
	],
	[
		"noUncheckedIndexedAccess",
		'const prices: Record<string, number> = { a: 1 };\nexport const doubled: number = prices["a"] * 2;\n',
	],
	[
		"noPropertyAccessFromIndexSignature",
		"interface Bag { [key: string]: string }\nexport function pick(bag: Bag): string | undefined {\n\treturn bag.foo;\n}\n",
	],
	[
		"erasableSyntaxOnly",
		'export enum Direction { Up = "UP", Down = "DOWN" }\n',
	],
	[
		"genericContractMismatch",
		'function mapFirst<T, U>(items: readonly T[], fn: (item: T) => U): U {\n\treturn fn(items[0] as T);\n}\nconst out = mapFirst(["000001.SZ"], (s) => s.toUpperCase());\nexport const wrong: number = out;\n',
	],
];

describe("TypeScript project coverage", () => {
	it("keeps strict indexed, optional property, and erasable syntax checks enabled across base and all referenced projects", () => {
		const baseCompilerOptions = readConfig(baseConfigPath)["compilerOptions"];
		expect(baseCompilerOptions).toMatchObject(REQUIRED_STRICT_OPTIONS);

		const projects = loadReferencedProjects();
		expect(projects).toHaveLength(4);
		for (const project of projects) {
			expect(project.compilerOptions, relative(workspaceRoot, project.configPath)).toMatchObject(
				REQUIRED_STRICT_OPTIONS,
			);
			expect(project.files.length, relative(workspaceRoot, project.configPath)).toBeGreaterThan(0);
		}
	});

	it("includes every cross-stack system TypeScript file", () => {
		const systemRoot = resolve(workspaceRoot, "tests/system");
		const systemFiles = collectTypeScriptFiles(systemRoot);
		expect(systemFiles.length).toBeGreaterThan(0);

		const projectFiles = new Set(loadReferencedProjects().flatMap((project) => project.files));
		const uncovered = systemFiles
			.filter((fileName) => !projectFiles.has(fileName))
			.map((fileName) => relative(workspaceRoot, fileName))
			.sort();

		expect(uncovered).toEqual([]);
	});

	it("rejects synthetic strict-mode violations via native tsc", () => {
		const tempRoot = mkdtempSync(join(tmpdir(), "ditto-ts7-probes-"));
		try {
			for (const [probeName, sourceCode] of SYNTHETIC_STRICT_PROBES) {
				const probeDir = join(tempRoot, probeName);
				mkdirSync(probeDir, { recursive: true });
				const probeFile = join(probeDir, "probe.ts");
				const probeConfig = join(probeDir, "tsconfig.json");
				writeFileSync(
					probeConfig,
					JSON.stringify(
						{
							extends: baseConfigPath,
							compilerOptions: { noEmit: true, types: [] },
							include: ["probe.ts"],
						},
						null,
						2,
					),
					"utf8",
				);
				writeFileSync(probeFile, sourceCode, "utf8");
				const result = spawnSync("node", ["--import", nodeRuntime, tscBin, "-p", probeConfig], {
					cwd: probeDir,
					encoding: "utf8",
				});
				expect(result.error, probeName).toBeUndefined();
				expect([1, 2], `${probeName}: ${result.stdout}\n${result.stderr}`).toContain(result.status);
				expect(`${result.stdout}\n${result.stderr}`, probeName).toMatch(/probe\.ts\(\d+,\d+\): error TS\d+:/);
			}
		} finally {
			rmSync(tempRoot, { recursive: true, force: true });
		}
	});
});
