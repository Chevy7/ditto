#!/usr/bin/env node
// ─────────────────────────────────────────────────────────────────────────
// Ditto V15 Token & Craft Floor Audit
// Machine-enforces:
//   1. 4 distinct surface elevation tiers in Mist and strictly ascending tiers in Carbon
//   2. Strict OKLCH lightness monotonicity of 9-step statistical scale (--st-n4..p4)
//   3. Hue separation >= 15° between Manual account identity and Warning status
//   4. Zero banned craft regressions (--blur-frosted, --status-pulse-duration,
//      JetBrains Mono references, inline style={{ in src/features/**)
//   5. Active production adoption of V15 .hairline-band / .num-currency / .num-decimal
// ─────────────────────────────────────────────────────────────────────────

import { readdirSync, readFileSync } from "node:fs";
import { dirname, extname, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { extractTokensFromCss, readAllTokenFiles, resolveColor } from "./token-utils.mjs";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WEB_ROOT = resolve(__dirname, "..");

function parseThemeTokens(tokenFiles) {
	const mist = {};
	const carbonOverrides = {};
	for (const { css } of tokenFiles) {
		const cleaned = css.replace(/\/\*[\s\S]*?\*\//g, "");
		const blockRe = /([^{}]+)\{([^{}]+)\}/g;
		for (const match of cleaned.matchAll(blockRe)) {
			const selector = match[1].trim();
			const body = match[2];
			const extracted = extractTokensFromCss(body);
			if (selector === ":root") {
				Object.assign(mist, extracted);
			} else if (selector === '[data-theme="carbon"]') {
				Object.assign(carbonOverrides, extracted);
			}
		}
	}
	return { mist, carbon: { ...mist, ...carbonOverrides } };
}

function circularHueDistance(h1, h2) {
	const diff = Math.abs(h1 - h2) % 360;
	return diff > 180 ? 360 - diff : diff;
}

function walkFiles(dir, exts) {
	const out = [];
	for (const entry of readdirSync(dir, { withFileTypes: true })) {
		const abs = resolve(dir, entry.name);
		if (entry.isDirectory()) {
			out.push(...walkFiles(abs, exts));
		} else if (entry.isFile() && exts.has(extname(entry.name))) {
			out.push(abs);
		}
	}
	return out;
}

function resolveTokenColor(rawValue, tokens, depth = 0) {
	if (!rawValue || depth > 12) return null;
	const trimmed = rawValue.trim().replace(/;$/, "");
	const varMatch = trimmed.match(/^var\(--([a-zA-Z0-9_-]+)(?:,\s*(.+))?\)$/);
	if (varMatch) {
		const target = tokens[varMatch[1]];
		if (target) return resolveTokenColor(target, tokens, depth + 1);
		if (varMatch[2]) return resolveTokenColor(varMatch[2], tokens, depth + 1);
		return null;
	}
	return resolveColor(trimmed, tokens);
}

export function auditTokenCraftValues({ mist, carbon }) {
	const errors = [];

	// 1. Surface elevation tiers (Mist: 4 distinct lightness tiers; Carbon: strictly ascending)
	const mistSurfaceNames = ["surface-canvas", "surface-app", "surface-panel-base", "surface-panel-elevated"];
	const mistSurfaceL = mistSurfaceNames.map((name) => ({
		name,
		color: resolveTokenColor(mist[name], mist),
	}));
	for (const item of mistSurfaceL) {
		if (!item.color) errors.push(`[mist] Unresolved surface token: --${item.name}`);
	}
	if (mistSurfaceL.every((x) => x.color)) {
		const distinctBuckets = new Set(mistSurfaceL.map((x) => Math.round(x.color.oklch.L * 1000)));
		if (distinctBuckets.size < 4) {
			errors.push(
				`[mist] Expected 4 distinct surface elevation lightness tiers (${mistSurfaceL.map((x) => `${x.name}=${x.color.oklch.L.toFixed(4)}`).join(", ")})`,
			);
		}
	}

	const carbonSurfaceNames = ["surface-app", "surface-panel-base", "surface-panel-elevated", "surface-overlay"];
	const carbonSurfaceL = carbonSurfaceNames.map((name) => ({
		name,
		color: resolveTokenColor(carbon[name], carbon),
	}));
	for (const item of carbonSurfaceL) {
		if (!item.color) errors.push(`[carbon] Unresolved surface token: --${item.name}`);
	}
	if (carbonSurfaceL.every((x) => x.color)) {
		for (let i = 1; i < carbonSurfaceL.length; i += 1) {
			const prev = carbonSurfaceL[i - 1];
			const curr = carbonSurfaceL[i];
			const delta = curr.color.oklch.L - prev.color.oklch.L;
			if (delta < 0.012) {
				errors.push(
					`[carbon] Surface elevation step too narrow or inverted: --${prev.name} (${prev.color.oklch.L.toFixed(3)}) -> --${curr.name} (${curr.color.oklch.L.toFixed(3)}), delta=${delta.toFixed(3)} < 0.012`,
				);
			}
		}
	}

	// 2. Strict lightness monotonicity of 9-step statistical scale (--st-n4..n1..0..p1..p4)
	// Mist (light):  n4 < n3 < n2 < n1 < 0  (negAscending=true)  and  0 > p1 > p2 > p3 > p4 (posAscending=false)
	// Carbon (dark): n4 > n3 > n2 > n1 > 0  (negAscending=false) and  0 < p1 < p2 < p3 < p4 (posAscending=true)
	const negSteps = ["st-n4", "st-n3", "st-n2", "st-n1", "st-0"];
	const posSteps = ["st-0", "st-p1", "st-p2", "st-p3", "st-p4"];

	for (const [themeName, tokens, negAscending, posAscending] of [
		["mist", mist, true, false],
		["carbon", carbon, false, true],
	]) {
		const checkBranch = (names, ascending) => {
			const resolved = names.map((n) => ({ name: n, color: resolveTokenColor(tokens[n], tokens) }));
			for (const r of resolved) {
				if (!r.color) {
					errors.push(`[${themeName}] Unresolved statistical token: --${r.name}`);
					return;
				}
			}
			for (let i = 1; i < resolved.length; i += 1) {
				const prev = resolved[i - 1];
				const curr = resolved[i];
				const ok = ascending ? curr.color.oklch.L > prev.color.oklch.L : curr.color.oklch.L < prev.color.oklch.L;
				if (!ok) {
					errors.push(
						`[${themeName}] Statistical lightness non-monotonic: --${prev.name} (L=${prev.color.oklch.L.toFixed(3)}) -> --${curr.name} (L=${curr.color.oklch.L.toFixed(3)})`,
					);
				}
			}
		};
		checkBranch(negSteps, negAscending);
		checkBranch(posSteps, posAscending);
	}

	// 3. Hue separation >= 15° between Manual account identity and Warning status
	for (const [themeName, tokens] of [
		["mist", mist],
		["carbon", carbon],
	]) {
		const warn = resolveTokenColor(tokens["status-warn-fg"], tokens);
		for (const manualToken of ["account-manual-fg", "chart-combo-manual"]) {
			const manual = resolveTokenColor(tokens[manualToken], tokens);
			if (!warn || !manual) {
				errors.push(`[${themeName}] Unresolved hue separation pair: --status-warn-fg vs --${manualToken}`);
				continue;
			}
			const dist = circularHueDistance(warn.oklch.H, manual.oklch.H);
			if (dist < 15) {
				errors.push(
					`[${themeName}] Hue collision: --${manualToken} (${manual.oklch.H.toFixed(1)}°) too close to --status-warn-fg (${warn.oklch.H.toFixed(1)}°), distance=${dist.toFixed(1)}° < 15°`,
				);
			}
		}
	}

	return errors;
}

export function runTokenCraftAudit(webRoot = WEB_ROOT) {
	const tokenFiles = readAllTokenFiles();
	const { mist, carbon } = parseThemeTokens(tokenFiles);
	const errors = [...auditTokenCraftValues({ mist, carbon })];

	// 4. Banned tokens & font references
	const styleFiles = walkFiles(resolve(webRoot, "src/styles"), new Set([".css"]));
	for (const file of styleFiles) {
		const content = readFileSync(file, "utf-8");
		const rel = relative(webRoot, file);
		if (content.includes("--blur-frosted")) {
			errors.push(`${rel}: banned token --blur-frosted must not be declared or referenced`);
		}
		if (content.includes("--status-pulse-duration") || content.includes("--status-pulse-easing")) {
			errors.push(`${rel}: banned pulse animation token must not be declared`);
		}
	}

	const srcFiles = walkFiles(resolve(webRoot, "src"), new Set([".ts", ".tsx", ".css"]));
	const testRe = /\.(?:test|spec)\.(?:ts|tsx)$/;
	let hairlineBandCount = 0;
	let numCurrencyCount = 0;

	for (const file of srcFiles) {
		if (testRe.test(file)) continue;
		const content = readFileSync(file, "utf-8");
		const rel = relative(webRoot, file).replaceAll("\\", "/");
		if (/jetbrains\s*mono|jetbrains-mono/i.test(content)) {
			errors.push(`${rel}: retired JetBrains Mono font reference found; use Geist Mono (--font-family-numeric)`);
		}
		if (rel.startsWith("src/features/")) {
			if (/\bstyle\s*=\s*\{\{/.test(content)) {
				errors.push(`${rel}: inline style={{...}} is forbidden in src/features/**`);
			}
			if (content.includes("hairline-band")) hairlineBandCount += 1;
			if (content.includes("num-currency") || content.includes("num-decimal")) numCurrencyCount += 1;
		}
	}

	// 5. Bare Unicode UI control arrows in UI/layout primitives & active production adoption of V15 utilities
	const bareUiArrowRe = />\s*[▾▴▸◂↗↙↖↘]\s*</;
	for (const file of srcFiles) {
		if (testRe.test(file)) continue;
		const rel = relative(webRoot, file).replaceAll("\\", "/");
		if (rel.startsWith("src/components/ui/") || rel.startsWith("src/components/layout/")) {
			const content = readFileSync(file, "utf-8");
			if (bareUiArrowRe.test(content)) {
				errors.push(`${rel}: bare Unicode UI arrow glyph found; use <DittoIcon /> instead`);
			}
		}
	}

	if (hairlineBandCount < 4) {
		errors.push(`V15 adoption gate: expected .hairline-band in >= 4 feature files, found ${hairlineBandCount}`);
	}
	if (numCurrencyCount < 3) {
		errors.push(
			`V15 adoption gate: expected .num-currency/.num-decimal in >= 3 feature files, found ${numCurrencyCount}`,
		);
	}

	return errors;
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
	const errors = runTokenCraftAudit();
	if (errors.length > 0) {
		console.error("\n## V15 Token & Craft Floor Audit FAILED\n");
		for (const err of errors) {
			console.error(`  - ${err}`);
		}
		process.exit(1);
	}
	console.log(
		"V15 Token & Craft Floor Audit passed (elevation, monotonicity, hue separation, zero banned craft, adoption).",
	);
}
