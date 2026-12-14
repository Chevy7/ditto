#!/usr/bin/env node

import { readdir, readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";

const RAW_COLOR_PATTERNS = [
	{ syntax: "hex", pattern: /#[0-9a-fA-F]{3,8}\b/gu },
	{ syntax: "rgb", pattern: /\brgba?\s*\(/giu },
	{ syntax: "hsl", pattern: /\bhsla?\s*\(/giu },
	{ syntax: "oklab", pattern: /\boklab\s*\(/giu },
	{ syntax: "oklch", pattern: /\boklch\s*\(/giu },
];

export function findRawColorPrimitives(source, filePath) {
	const searchable = source.replace(/\/\*[\s\S]*?\*\//gu, (c) => c.replace(/[^\n]/gu, " "));
	const findings = [];
	for (const { syntax, pattern } of RAW_COLOR_PATTERNS) {
		pattern.lastIndex = 0;
		for (const m of searchable.matchAll(pattern)) {
			const index = m.index ?? 0;
			findings.push({ filePath, index, line: searchable.slice(0, index).split("\n").length, syntax, value: m[0] });
		}
	}
	return findings.sort((a, b) => a.index - b.index);
}

export function isCanonicalTokenFile(relativeWebPath) {
	const normalized = relativeWebPath.replaceAll("\\", "/");
	return normalized.startsWith("src/styles/design-tokens/") && normalized.endsWith(".css");
}

const REPOSITORY_ROOT = path.resolve(import.meta.dirname, "../..");
const WEB_ROOT = path.join(REPOSITORY_ROOT, "apps/web");
const SOURCE_EXTENSIONS = new Set([".css", ".js", ".jsx", ".ts", ".tsx"]);
const TS_EXTENSIONS = new Set([".ts", ".tsx"]);
const { parseSync: parseSwcSync } = createRequire(path.join(WEB_ROOT, "package.json"))("@swc/core");
const TEST_MODULE = /\.(?:test|spec)\.(?:js|jsx|ts|tsx)$/u;
const SUPPRESSION = /@ts-ignore|@ts-expect-error/u;
const VITE_BASE_URL = /\bVITE_API_BASE_URL\b/u;
const NETWORK_GLOBAL_NAMES = new Set(["fetch", "EventSource", "XMLHttpRequest", "WebSocket"]);
const SEND_BEACON = /\bnavigator\??\.sendBeacon\b/u;
const CODE_TOKEN = /"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`|\/\/[^\n]*|\/\*[\s\S]*?\*\//gu;
const NETWORK_CAPABILITY_ZONE = /^src\/(?:api|mocks|test|tests)\//u;
const COLOR_MATH_ZONE = /^src\/lib\/oklch\.ts$/u;
const QUALIFIED_NETWORK_ACCESS = /\b(?:window|globalThis|self)\??\.(?:fetch|EventSource|XMLHttpRequest|WebSocket)\b/u;
const COMPUTED_NETWORK_ACCESS = /\b(?:window|globalThis|self|navigator)\??\.?\[\s*([^\]]*)\]/gu;

function hasTsImportType(source, extension) {
	if (!TS_EXTENSIONS.has(extension) || !source.includes("import")) return false;
	const stack = [parseSwcSync(source, { syntax: "typescript", tsx: extension === ".tsx" })];
	while (stack.length > 0) {
		const node = stack.pop();
		if (!node || typeof node !== "object") continue;
		if (Array.isArray(node)) {
			for (const item of node) stack.push(item);
			continue;
		}
		if (node.type === "TsImportType") return true;
		for (const value of Object.values(node)) {
			if (value && typeof value === "object") stack.push(value);
		}
	}
	return false;
}

function reportsQualifiedNetworkAccess(code) {
	if (QUALIFIED_NETWORK_ACCESS.test(code)) return true;
	for (const match of code.matchAll(COMPUTED_NETWORK_ACCESS)) {
		const fragment = match[1] ?? "";
		if (!/["'`]/u.test(fragment)) continue;
		const folded = fragment.replace(/["'`\s+]/gu, "");
		if (folded === "sendBeacon" || NETWORK_GLOBAL_NAMES.has(folded)) return true;
	}
	return false;
}

async function sourceFiles(directory) {
	const files = [];
	for (const entry of await readdir(directory, { withFileTypes: true })) {
		const absolute = path.join(directory, entry.name);
		if (entry.isDirectory()) files.push(...(await sourceFiles(absolute)));
		else if (entry.isFile() && SOURCE_EXTENSIONS.has(path.extname(entry.name))) files.push(absolute);
	}
	return files;
}

/**
 * Regex/AST policies that dependency-cruiser and Biome cannot express.
 */
export async function runFrontendGates(webRoot = WEB_ROOT) {
	const errors = [];
	for (const file of await sourceFiles(path.join(webRoot, "src"))) {
		const text = await readFile(file, "utf8");
		const rel = path.relative(webRoot, file).split(path.sep).join("/");
		const loc = path.relative(webRoot, file);
		if (VITE_BASE_URL.test(text)) {
			errors.push(`${loc}: production API routing must come from runtime config`);
		}
		const inNetworkZone = NETWORK_CAPABILITY_ZONE.test(rel) || TEST_MODULE.test(file);
		const codeOnly = text.replace(CODE_TOKEN, (token) => (token.startsWith("/") ? "" : token));
		if (SEND_BEACON.test(codeOnly) && !inNetworkZone) {
			errors.push(`${loc}: sendBeacon access is restricted to src/api and test scaffolding`);
		}
		if (reportsQualifiedNetworkAccess(codeOnly) && !inNetworkZone) {
			errors.push(`${loc}: qualified network global access is restricted to src/api and test scaffolding`);
		}
		if (TEST_MODULE.test(file)) continue;
		if (SUPPRESSION.test(text)) {
			errors.push(`${loc}: TypeScript suppression is forbidden`);
		}
		try {
			if (hasTsImportType(text, path.extname(file))) {
				errors.push(`${loc}: inline import() type queries are forbidden; use top-level import type`);
			}
		} catch (error) {
			errors.push(`${loc}: failed to parse TypeScript AST for inline import() check: ${error instanceof Error ? error.message : String(error)}`);
		}
		if (isCanonicalTokenFile(rel) || COLOR_MATH_ZONE.test(rel)) continue;
		for (const f of findRawColorPrimitives(text, rel)) {
			errors.push(`${loc}:${f.line}: raw ${f.syntax} color must be defined in src/styles/design-tokens`);
		}
	}
	return errors;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
	const errors = await runFrontendGates();
	if (errors.length > 0) {
		process.stderr.write(`${errors.join("\n")}\n`);
		process.exit(1);
	}
	process.stdout.write("Frontend regex gates passed.\n");
}
