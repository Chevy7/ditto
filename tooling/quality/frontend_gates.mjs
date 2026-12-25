#!/usr/bin/env node

import { readdir, readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";

const RAW_COLOR_PATTERNS = [
	["hex", /#[0-9a-fA-F]{3,8}\b/gu],
	["rgb", /\brgba?\s*\(/giu],
	["hsl", /\bhsla?\s*\(/giu],
	["oklab", /\boklab\s*\(/giu],
	["oklch", /\boklch\s*\(/giu],
];

export function findRawColorPrimitives(source, filePath) {
	const searchable = source.replace(/\/\*[\s\S]*?\*\//gu, (c) => c.replace(/[^\n]/gu, " "));
	const findings = [];
	for (const [syntax, pattern] of RAW_COLOR_PATTERNS) {
		pattern.lastIndex = 0;
		for (const m of searchable.matchAll(pattern)) {
			const index = m.index ?? 0;
			findings.push({ filePath, index, line: searchable.slice(0, index).split("\n").length, syntax, value: m[0] });
		}
	}
	return findings.sort((a, b) => a.index - b.index);
}

export function isCanonicalTokenFile(relativeWebPath) {
	const n = relativeWebPath.replaceAll("\\", "/");
	return n.startsWith("src/styles/design-tokens/") && n.endsWith(".css");
}

const REPO_ROOT = path.resolve(import.meta.dirname, "../..");
const WEB_ROOT = path.join(REPO_ROOT, "apps/web");
const SRC_EXTS = new Set([".css", ".js", ".jsx", ".ts", ".tsx"]);
const TS_EXTS = new Set([".ts", ".tsx"]);
const { parseSync: parseSwcSync } = createRequire(path.join(WEB_ROOT, "package.json"))("@swc/core");
const TEST_MOD = /\.(?:test|spec)\.(?:js|jsx|ts|tsx)$/u;
const SUPPRESSION = /@ts-ignore|@ts-expect-error/u;
const VITE_BASE = /\bVITE_API_BASE_URL\b/u;
const NET_NAMES = new Set(["fetch", "EventSource", "XMLHttpRequest", "WebSocket"]);
const SEND_BEACON = /\bnavigator\??\.sendBeacon\b/u;
const CODE_TOK = /"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`|\/\/[^\n]*|\/\*[\s\S]*?\*\//gu;
const NET_ZONE = /^src\/(?:api|mocks|test|tests)\//u;
const COLOR_ZONE = /^src\/lib\/oklch\.ts$/u;
const QUAL_NET = /\b(?:window|globalThis|self)\??\.(?:fetch|EventSource|XMLHttpRequest|WebSocket)\b/u;
const COMP_NET = /\b(?:window|globalThis|self|navigator)\??\.?\[\s*([^\]]*)\]/gu;
const SPRINT_CODENAME_FILENAME = /(?:^|[-_.])(?:n1[a-c]|n3[a-c]|n3ab|n4|a2[a-c]|a3[a-c]|s\d+[a-z])(?:[-_.]|$)/iu;
const FEATURE_BARREL_PATH = /^src\/features\/[^/]+\/index\.tsx?$/u;
const LEAKED_WIRE_DTO_EXPORT = /(?:Request|Response)$/u;
const QUERY_FACTORY_MODULE = /^src\/(?:entities|features)\/[^/]+\/(?:[^/]+\/)?queries\/[^/]+\.tsx?$/u;
const QUERY_HOOK_NAMES = new Set(["useQuery", "useSuspenseQuery", "useQueries", "useSuspenseQueries"]);

function objectHasInlineQueryConfig(objExpr) {
	return (objExpr.properties ?? []).some((prop) => {
		if (prop.type === "Identifier") return prop.value === "queryKey" || prop.value === "queryFn";
		if (prop.type === "KeyValueProperty" || prop.type === "MethodProperty") {
			const key = prop.key?.value ?? prop.key?.name;
			return key === "queryKey" || key === "queryFn";
		}
		return false;
	});
}

export function findInlineUseQueryCalls(source, ext = ".ts") {
	if (!TS_EXTS.has(ext) || !/\buse(?:Suspense)?Quer(?:y|ies)\b/u.test(source)) return [];
	const ast = parseSwcSync(source, { syntax: "typescript", tsx: ext === ".tsx" });
	const buf = Buffer.from(source, "utf8");
	const lineStarts = [0];
	for (let i = 0; i < buf.length; i += 1) if (buf[i] === 0x0a) lineStarts.push(i + 1);
	const lineOf = (spanStart) => {
		const offset = Math.max(0, (spanStart ?? 1) - 1);
		let lo = 0;
		let hi = lineStarts.length - 1;
		while (lo <= hi) {
			const mid = (lo + hi) >> 1;
			if (lineStarts[mid] <= offset) lo = mid + 1;
			else hi = mid - 1;
		}
		return Math.max(1, hi + 1);
	};
	const violations = [];
	const stack = [ast];
	while (stack.length > 0) {
		const node = stack.pop();
		if (!node || typeof node !== "object") continue;
		if (Array.isArray(node)) {
			stack.push(...node);
			continue;
		}
		if (node.type === "CallExpression") {
			const calleeName =
				node.callee?.type === "Identifier"
					? node.callee.value
					: node.callee?.type === "MemberExpression" && node.callee.property?.type === "Identifier"
						? node.callee.property.value
						: null;
			const firstArg = node.arguments?.[0]?.expression;
			if (calleeName && QUERY_HOOK_NAMES.has(calleeName) && firstArg?.type === "ObjectExpression") {
				if (calleeName === "useQuery" || calleeName === "useSuspenseQuery") {
					violations.push({ line: lineOf(node.span?.start), hook: calleeName });
				} else {
					const queriesProp = (firstArg.properties ?? []).find(
						(p) => p.type === "KeyValueProperty" && (p.key?.value ?? p.key?.name) === "queries",
					);
					const subStack = [queriesProp?.value];
					while (subStack.length > 0) {
						const sub = subStack.pop();
						if (!sub || typeof sub !== "object") continue;
						if (Array.isArray(sub)) {
							subStack.push(...sub);
							continue;
						}
						if (sub.type === "ObjectExpression" && objectHasInlineQueryConfig(sub)) {
							violations.push({ line: lineOf(sub.span?.start), hook: calleeName });
							break;
						}
						for (const v of Object.values(sub)) if (v && typeof v === "object") subStack.push(v);
					}
				}
			}
		}
		for (const v of Object.values(node)) if (v && typeof v === "object") stack.push(v);
	}
	return violations.sort((a, b) => a.line - b.line);
}

export function hasSprintCodenameFilename(relativeWebPath) {
	const base = path.basename(relativeWebPath);
	return SPRINT_CODENAME_FILENAME.test(base);
}

function collectBindingNames(pattern, out) {
	if (!pattern || typeof pattern !== "object") return;
	if (pattern.type === "Identifier" && typeof pattern.value === "string") {
		out.push(pattern.value);
	} else if (pattern.type === "ObjectPattern") {
		for (const prop of pattern.properties ?? []) {
			if (prop.type === "KeyValuePatternProperty") collectBindingNames(prop.value, out);
			else if (prop.type === "AssignmentPatternProperty") collectBindingNames(prop.key, out);
			else if (prop.type === "RestElement") collectBindingNames(prop.argument, out);
		}
	} else if (pattern.type === "ArrayPattern") {
		for (const elem of pattern.elements ?? []) collectBindingNames(elem, out);
	} else if (pattern.type === "AssignmentPattern") {
		collectBindingNames(pattern.left, out);
	} else if (pattern.type === "RestElement") {
		collectBindingNames(pattern.argument, out);
	}
}

export function findLeakedFeatureBarrelExports(source, ext = ".ts") {
	if (!TS_EXTS.has(ext)) return [];
	const ast = parseSwcSync(source, { syntax: "typescript", tsx: ext === ".tsx" });
	const leaked = [];
	for (const stmt of ast.body ?? []) {
		if (stmt.type === "ExportAllDeclaration") {
			leaked.push(`* from ${stmt.source?.value ?? "unknown"}`);
		} else if (stmt.type === "ExportNamedDeclaration") {
			for (const spec of stmt.specifiers ?? []) {
				if (spec.type === "ExportNamespaceSpecifier") {
					leaked.push(`* as ${spec.name?.value ?? "unknown"} from ${stmt.source?.value ?? "unknown"}`);
					continue;
				}
				const name = spec.exported?.value ?? spec.orig?.value;
				if (typeof name === "string" && LEAKED_WIRE_DTO_EXPORT.test(name)) leaked.push(name);
			}
		} else if (stmt.type === "ExportDeclaration") {
			const decl = stmt.declaration;
			if (decl?.type === "VariableDeclaration") {
				const names = [];
				for (const item of decl.declarations ?? []) collectBindingNames(item.id, names);
				for (const name of names) {
					if (LEAKED_WIRE_DTO_EXPORT.test(name)) leaked.push(name);
				}
			} else {
				const name = decl?.identifier?.value ?? decl?.id?.value;
				if (typeof name === "string" && LEAKED_WIRE_DTO_EXPORT.test(name)) leaked.push(name);
			}
		}
	}
	return leaked;
}

function hasTsImportType(source, ext) {
	if (!TS_EXTS.has(ext) || !source.includes("import")) return false;
	const stack = [parseSwcSync(source, { syntax: "typescript", tsx: ext === ".tsx" })];
	while (stack.length > 0) {
		const n = stack.pop();
		if (!n || typeof n !== "object") continue;
		if (Array.isArray(n)) { stack.push(...n); continue; }
		if (n.type === "TsImportType") return true;
		for (const v of Object.values(n)) if (v && typeof v === "object") stack.push(v);
	}
	return false;
}

function reportsQualifiedNetworkAccess(code) {
	if (QUAL_NET.test(code)) return true;
	for (const m of code.matchAll(COMP_NET)) {
		const frag = m[1] ?? "";
		if (!/["'`]/u.test(frag)) continue;
		const folded = frag.replace(/["'`\s+]/gu, "");
		if (folded === "sendBeacon" || NET_NAMES.has(folded)) return true;
	}
	return false;
}

async function sourceFiles(dir) {
	const files = [];
	for (const e of await readdir(dir, { withFileTypes: true })) {
		const abs = path.join(dir, e.name);
		if (e.isDirectory()) files.push(...(await sourceFiles(abs)));
		else if (e.isFile() && SRC_EXTS.has(path.extname(e.name))) files.push(abs);
	}
	return files;
}

/** Regex/AST policies that dependency-cruiser and Biome cannot express. */
export async function runFrontendGates(webRoot = WEB_ROOT) {
	const errors = [];
	for (const file of await sourceFiles(path.join(webRoot, "src"))) {
		const text = await readFile(file, "utf8");
		const loc = path.relative(webRoot, file);
		const rel = loc.split(path.sep).join("/");
		if (hasSprintCodenameFilename(rel)) {
			errors.push(`${loc}: filename must describe durable capability rather than sprint codename`);
		}
		if (VITE_BASE.test(text)) errors.push(`${loc}: production API routing must come from runtime config`);
		const inNet = NET_ZONE.test(rel) || TEST_MOD.test(file);
		const codeOnly = text.replace(CODE_TOK, (t) => (t.startsWith("/") ? "" : t));
		if (SEND_BEACON.test(codeOnly) && !inNet) errors.push(`${loc}: sendBeacon access is restricted to src/api and test scaffolding`);
		if (reportsQualifiedNetworkAccess(codeOnly) && !inNet) errors.push(`${loc}: qualified network global access is restricted to src/api and test scaffolding`);
		if (TEST_MOD.test(file)) continue;
		if (SUPPRESSION.test(text)) errors.push(`${loc}: TypeScript suppression is forbidden`);
		try {
			if (hasTsImportType(text, path.extname(file))) errors.push(`${loc}: inline import() type queries are forbidden; use top-level import type`);
			if (FEATURE_BARREL_PATH.test(rel)) {
				for (const name of findLeakedFeatureBarrelExports(text, path.extname(file))) {
					errors.push(`${loc}: feature public barrel must not re-export wire DTO type '${name}'`);
				}
			}
			if (!QUERY_FACTORY_MODULE.test(rel)) {
				for (const v of findInlineUseQueryCalls(text, path.extname(file))) {
					errors.push(
						`${loc}:${v.line}: inline ${v.hook}({...}) configuration is forbidden outside queries/ factories; pass a queryOptions() factory`,
					);
				}
			}
		} catch (e) {
			errors.push(`${loc}: failed to parse TypeScript AST for inline import() check: ${e instanceof Error ? e.message : String(e)}`);
		}
		if (isCanonicalTokenFile(rel) || COLOR_ZONE.test(rel)) continue;
		for (const f of findRawColorPrimitives(text, rel)) errors.push(`${loc}:${f.line}: raw ${f.syntax} color must be defined in src/styles/design-tokens`);
	}
	return errors;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
	const errors = await runFrontendGates();
	if (errors.length > 0) { process.stderr.write(`${errors.join("\n")}\n`); process.exit(1); }
	process.stdout.write("Frontend regex gates passed.\n");
}
