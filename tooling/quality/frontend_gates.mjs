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
const SINGLE_QUERY_HOOKS = new Set([
	"useQuery",
	"useSuspenseQuery",
	"useInfiniteQuery",
	"useSuspenseInfiniteQuery",
]);
const MULTI_QUERY_HOOKS = new Set(["useQueries", "useSuspenseQueries"]);
const QUERY_FACTORIES = new Set(["queryOptions", "infiniteQueryOptions"]);
const CLIENT_QUERY_METHODS = new Set([
	"fetchQuery",
	"prefetchQuery",
	"ensureQueryData",
	"fetchInfiniteQuery",
	"prefetchInfiniteQuery",
]);
const QUERY_GATE_PREFILTER =
	/(?:@tanstack\/react-query|\b(?:use(?:Suspense)?(?:Infinite)?Quer(?:y|ies)|(?:infinite)?[Qq]ueryOptions|(?:pre)?fetch(?:Infinite)?Query|ensureQueryData)\b)/u;
const TS_EXPR_WRAPPERS = new Set([
	"ParenthesisExpression",
	"TsAsExpression",
	"TsSatisfiesExpression",
	"TsTypeAssertion",
	"TsNonNullExpression",
	"TsInstantiation",
	"TsConstAssertion",
]);

function unwrapSwcExpr(expr) {
	let cur = expr;
	while (cur && typeof cur === "object" && TS_EXPR_WRAPPERS.has(cur.type)) {
		cur = cur.expression;
	}
	return cur;
}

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

export function findInlineUseQueryCalls(source, ext = ".ts", options = {}) {
	const inQueryFactoryModule = Boolean(options.inQueryFactoryModule);
	if (!TS_EXTS.has(ext) || !QUERY_GATE_PREFILTER.test(source)) return [];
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

	const aliasMap = new Map();
	for (const name of [...SINGLE_QUERY_HOOKS, ...MULTI_QUERY_HOOKS, ...QUERY_FACTORIES]) {
		aliasMap.set(name, name);
	}
	const nsSet = new Set();
	for (const stmt of ast.body ?? []) {
		if (stmt.type !== "ImportDeclaration" || stmt.source?.value !== "@tanstack/react-query") continue;
		for (const spec of stmt.specifiers ?? []) {
			if (spec.type === "ImportNamespaceSpecifier" && spec.local?.value) {
				nsSet.add(spec.local.value);
			} else if (spec.type === "ImportSpecifier" && spec.local?.value) {
				const imported = spec.imported?.value ?? spec.local.value;
				aliasMap.set(spec.local.value, imported);
			}
		}
	}

	const constBindings = new Map();
	const collectStack = [ast];
	while (collectStack.length > 0) {
		const n = collectStack.pop();
		if (!n || typeof n !== "object") continue;
		if (Array.isArray(n)) {
			collectStack.push(...n);
			continue;
		}
		if (n.type === "VariableDeclarator" && n.id?.type === "Identifier" && n.init) {
			const list = constBindings.get(n.id.value) ?? [];
			list.push(unwrapSwcExpr(n.init));
			constBindings.set(n.id.value, list);
		}
		for (const v of Object.values(n)) if (v && typeof v === "object") collectStack.push(v);
	}

	const resolveExprs = (expr, seen = new Set()) => {
		const cur = unwrapSwcExpr(expr);
		if (!cur || typeof cur !== "object") return [];
		if (cur.type === "Identifier") {
			if (seen.has(cur.value)) return [];
			const nextSeen = new Set(seen);
			nextSeen.add(cur.value);
			return (constBindings.get(cur.value) ?? []).flatMap((init) => resolveExprs(init, nextSeen));
		}
		if (cur.type === "ConditionalExpression") {
			return [...resolveExprs(cur.consequent, seen), ...resolveExprs(cur.alternate, seen)];
		}
		return [cur];
	};

	const subtreeHasInlineQueryObject = (rootExpr) => {
		const seenIds = new Set();
		const subStack = [rootExpr];
		while (subStack.length > 0) {
			const raw = subStack.pop();
			const sub = unwrapSwcExpr(raw);
			if (!sub || typeof sub !== "object") continue;
			if (Array.isArray(sub)) {
				subStack.push(...sub);
				continue;
			}
			if (sub.type === "Identifier" && constBindings.has(sub.value) && !seenIds.has(sub.value)) {
				seenIds.add(sub.value);
				subStack.push(...(constBindings.get(sub.value) ?? []));
				continue;
			}
			if (sub.type === "ObjectExpression" && objectHasInlineQueryConfig(sub)) {
				return sub;
			}
			for (const v of Object.values(sub)) if (v && typeof v === "object") subStack.push(v);
		}
		return null;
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
			let canonical = null;
			if (node.callee?.type === "Identifier") {
				canonical = aliasMap.get(node.callee.value) ?? null;
			} else if (node.callee?.type === "MemberExpression" && node.callee.property?.type === "Identifier") {
				const prop = node.callee.property.value;
				const obj = unwrapSwcExpr(node.callee.object);
				if (obj?.type === "Identifier" && nsSet.has(obj.value)) {
					canonical = prop;
				} else if (CLIENT_QUERY_METHODS.has(prop)) {
					canonical = prop;
				}
			}

			if (canonical) {
				if (inQueryFactoryModule) {
					if (SINGLE_QUERY_HOOKS.has(canonical) || MULTI_QUERY_HOOKS.has(canonical)) {
						violations.push({ line: lineOf(node.span?.start), hook: canonical });
					}
				} else if (QUERY_FACTORIES.has(canonical)) {
					violations.push({ line: lineOf(node.span?.start), hook: canonical });
				} else if (SINGLE_QUERY_HOOKS.has(canonical) || CLIENT_QUERY_METHODS.has(canonical)) {
					const resolvedArgs = resolveExprs(node.arguments?.[0]?.expression);
					if (resolvedArgs.some((arg) => arg.type === "ObjectExpression")) {
						violations.push({ line: lineOf(node.span?.start), hook: canonical });
					}
				} else if (MULTI_QUERY_HOOKS.has(canonical)) {
					for (const arg of resolveExprs(node.arguments?.[0]?.expression)) {
						if (arg.type !== "ObjectExpression") continue;
						const queriesProp = (arg.properties ?? []).find(
							(p) =>
								(p.type === "KeyValueProperty" && (p.key?.value ?? p.key?.name) === "queries") ||
								(p.type === "Identifier" && p.value === "queries"),
						);
						const target = queriesProp?.type === "KeyValueProperty" ? queriesProp.value : queriesProp;
						const offending = target ? subtreeHasInlineQueryObject(target) : null;
						if (offending) {
							violations.push({ line: lineOf(offending.span?.start ?? node.span?.start), hook: canonical });
							break;
						}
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

const NON_CAST_EXPR_WRAPPERS = new Set([
	"ParenthesisExpression",
	"TsSatisfiesExpression",
	"TsNonNullExpression",
	"TsInstantiation",
	"TsConstAssertion",
]);

function isTopUnknownTypeNode(typeNode) {
	let cur = typeNode;
	while (cur && typeof cur === "object" && cur.type === "TsParenthesizedType") {
		cur = cur.typeAnnotation;
	}
	if (!cur || typeof cur !== "object") return false;
	if (cur.type === "TsKeywordType" && cur.kind === "unknown") return true;
	if (cur.type === "TsUnionType" && Array.isArray(cur.types)) {
		return cur.types.some((branch) => isTopUnknownTypeNode(branch));
	}
	return false;
}

export function findDoubleUnknownCasts(source, ext = ".ts") {
	if (!TS_EXTS.has(ext) || !source.includes("unknown")) return [];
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
	const lines = [];
	const stack = [ast];
	while (stack.length > 0) {
		const n = stack.pop();
		if (!n || typeof n !== "object") continue;
		if (Array.isArray(n)) { stack.push(...n); continue; }
		if (n.type === "TsAsExpression" || n.type === "TsTypeAssertion") {
			let inner = n.expression;
			while (inner && typeof inner === "object" && NON_CAST_EXPR_WRAPPERS.has(inner.type)) {
				inner = inner.expression;
			}
			if (
				inner &&
				(inner.type === "TsAsExpression" || inner.type === "TsTypeAssertion") &&
				isTopUnknownTypeNode(inner.typeAnnotation)
			) {
				lines.push(lineOf(n.span?.start));
			}
		}
		for (const v of Object.values(n)) if (v && typeof v === "object") stack.push(v);
	}
	return lines.sort((a, b) => a - b);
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
			if (!inNet) {
				for (const line of findDoubleUnknownCasts(text, path.extname(file))) {
					errors.push(`${loc}:${line}: double 'as unknown as' type cast is forbidden across owned seams; parse or align types explicitly`);
				}
			}
			if (FEATURE_BARREL_PATH.test(rel)) {
				for (const name of findLeakedFeatureBarrelExports(text, path.extname(file))) {
					errors.push(`${loc}: feature public barrel must not re-export wire DTO type '${name}'`);
				}
			}
			const inQueryFactoryModule = QUERY_FACTORY_MODULE.test(rel);
			for (const v of findInlineUseQueryCalls(text, path.extname(file), { inQueryFactoryModule })) {
				const detail = inQueryFactoryModule
					? `React Query hook '${v.hook}' is forbidden inside queries/ factory modules; export queryOptions() / infiniteQueryOptions() factories only`
					: `inline ${v.hook}({...}) configuration is forbidden outside queries/ factories; pass a queryOptions() factory`;
				errors.push(`${loc}:${v.line}: ${detail}`);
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
