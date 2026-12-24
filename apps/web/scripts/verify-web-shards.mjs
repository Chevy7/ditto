#!/usr/bin/env node

import { createHash } from "node:crypto";
import {
	existsSync,
	lstatSync,
	mkdirSync,
	readdirSync,
	readFileSync,
	realpathSync,
	renameSync,
	writeFileSync,
} from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { WEB_COVERAGE_EXCLUDE, WEB_COVERAGE_INCLUDE } from "../vitest-coverage-scope.mjs";

const SCHEMA = "ditto.web-shard.v1";

function sha256RegularFile(filePath, label) {
	if (!existsSync(filePath)) {
		throw new Error(`missing ${label}: ${filePath}`);
	}
	const st = lstatSync(filePath);
	if (st.isSymbolicLink() || !st.isFile()) {
		throw new Error(`${label} must be a regular non-symlink file: ${filePath}`);
	}
	const bytes = readFileSync(filePath);
	if (bytes.length === 0) {
		throw new Error(`empty ${label}: ${filePath}`);
	}
	return createHash("sha256").update(bytes).digest("hex");
}

function atomicWriteJson(targetPath, payload) {
	mkdirSync(path.dirname(targetPath), { recursive: true });
	const tmpPath = `${targetPath}.${process.pid}.tmp`;
	writeFileSync(tmpPath, `${JSON.stringify(payload, null, 2)}\n`, "utf8");
	renameSync(tmpPath, targetPath);
}

function parseIntArg(raw, name) {
	if (!/^\d+$/.test(String(raw ?? ""))) {
		throw new Error(`invalid integer for ${name}: ${raw}`);
	}
	return Number.parseInt(raw, 10);
}

function assertCleanDirectory(dir, label) {
	if (!existsSync(dir)) {
		throw new Error(`${label} does not exist: ${dir}`);
	}
	const st = lstatSync(dir);
	if (st.isSymbolicLink() || !st.isDirectory()) {
		throw new Error(`${label} must be a real directory: ${dir}`);
	}
}

/**
 * Record a tamper-evident manifest in ``manifestsDir`` for a Vitest blob in ``blobsDir``.
 * Keeping manifests strictly outside ``blobsDir`` prevents Vitest ``--merge-reports``
 * (which feeds every file in ``blobsDir`` to flatted.parse) from choking on manifests.
 */
export function recordShardManifest({ blobsDir, manifestsDir, index, count, commit }) {
	const idx = parseIntArg(index, "--index");
	const total = parseIntArg(count, "--count");
	if (idx < 1 || idx > total || total < 1) {
		throw new Error(`invalid shard coordinates: ${idx}/${total}`);
	}
	if (!commit || typeof commit !== "string" || !commit.trim()) {
		throw new Error("--commit must be a non-empty string");
	}
	if (path.resolve(blobsDir) === path.resolve(manifestsDir)) {
		throw new Error("blobsDir and manifestsDir must be distinct directories");
	}
	const blobName = `blob-${idx}-${total}.json`;
	const blobPath = path.join(blobsDir, blobName);
	const digest = sha256RegularFile(blobPath, "shard blob");
	const manifest = {
		schema: SCHEMA,
		commit: commit.trim(),
		index: idx,
		count: total,
		blob: blobName,
		blob_sha256: digest,
	};
	const manifestPath = path.join(manifestsDir, `shard-${idx}-${total}.json`);
	atomicWriteJson(manifestPath, manifest);
	return manifest;
}

/**
 * Fail closed unless ``blobsDir`` contains exclusively expected blobs and
 * ``manifestsDir`` contains exclusively matching, non-stale, untampered manifests.
 */
export function verifyShardManifests({ blobsDir, manifestsDir, count, commit }) {
	const total = parseIntArg(count, "--count");
	if (total < 1) throw new Error(`invalid --count: ${total}`);
	if (!commit || typeof commit !== "string" || !commit.trim()) {
		throw new Error("--commit must be a non-empty string");
	}
	if (path.resolve(blobsDir) === path.resolve(manifestsDir)) {
		throw new Error("blobsDir and manifestsDir must be distinct directories");
	}
	const expectedCommit = commit.trim();
	assertCleanDirectory(blobsDir, "blobs directory");
	assertCleanDirectory(manifestsDir, "manifests directory");

	const expectedBlobs = new Set();
	const expectedManifests = new Set();
	for (let i = 1; i <= total; i++) {
		expectedBlobs.add(`blob-${i}-${total}.json`);
		expectedManifests.add(`shard-${i}-${total}.json`);
	}
	// Exhaustively validate EVERY entry (no prefix filtering) so stray files or
	// subdirectories cannot smuggle past verification into Vitest readBlobs().
	const actualBlobs = readdirSync(blobsDir).sort();
	const actualManifests = readdirSync(manifestsDir).sort();
	if (actualManifests.length !== total || actualManifests.some((name) => !expectedManifests.has(name))) {
		throw new Error(
			`shard manifest set mismatch: expected ${[...expectedManifests].sort().join(", ")}; found ${actualManifests.join(", ")}`,
		);
	}
	if (actualBlobs.length !== total || actualBlobs.some((name) => !expectedBlobs.has(name))) {
		throw new Error(
			`shard blob set mismatch: expected ${[...expectedBlobs].sort().join(", ")}; found ${actualBlobs.join(", ")}`,
		);
	}

	const verified = [];
	for (let i = 1; i <= total; i++) {
		const manifestName = `shard-${i}-${total}.json`;
		const manifestPath = path.join(manifestsDir, manifestName);
		const mst = lstatSync(manifestPath);
		if (mst.isSymbolicLink() || !mst.isFile()) {
			throw new Error(`manifest must be a regular non-symlink file: ${manifestName}`);
		}
		let parsed;
		try {
			parsed = JSON.parse(readFileSync(manifestPath, "utf8"));
		} catch (err) {
			throw new Error(`malformed manifest ${manifestName}: ${err.message}`);
		}
		const expectedBlob = `blob-${i}-${total}.json`;
		if (
			!parsed ||
			typeof parsed !== "object" ||
			Array.isArray(parsed) ||
			parsed.schema !== SCHEMA ||
			parsed.commit !== expectedCommit ||
			parsed.index !== i ||
			parsed.count !== total ||
			parsed.blob !== expectedBlob ||
			typeof parsed.blob_sha256 !== "string"
		) {
			throw new Error(`stale or invalid shard manifest: ${manifestName}`);
		}
		const blobPath = path.join(blobsDir, expectedBlob);
		const actualSha = sha256RegularFile(blobPath, `shard blob ${expectedBlob}`);
		if (actualSha !== parsed.blob_sha256) {
			throw new Error(`tampered shard blob digest mismatch: ${expectedBlob}`);
		}
		verified.push(parsed);
	}
	return verified;
}

/**
 * Enumerate every source file matching the shared vitest-coverage-scope include/exclude.
 */
export function collectExpectedCoverageFiles(webRoot) {
	const srcRoot = path.join(webRoot, "src");
	const out = [];
	function walk(current) {
		for (const entry of readdirSync(current, { withFileTypes: true })) {
			if (entry.name.startsWith(".")) continue;
			const full = path.join(current, entry.name);
			if (entry.isDirectory()) {
				walk(full);
			} else if (entry.isFile()) {
				const rel = path.relative(webRoot, full).replace(/\\/g, "/");
				const included = WEB_COVERAGE_INCLUDE.some((pat) => path.matchesGlob(rel, pat));
				const excluded = WEB_COVERAGE_EXCLUDE.some((pat) => path.matchesGlob(rel, pat));
				if (included && !excluded) {
					out.push(rel);
				}
			}
		}
	}
	walk(srcRoot);
	return out.sort();
}

function normalizeCoverageKey(key, resolvedWeb, realWeb) {
	const norm = key.replace(/\\/g, "/");
	if (path.isAbsolute(key)) {
		const resolvedKey = path.resolve(key);
		for (const base of [resolvedWeb, realWeb]) {
			const rel = path.relative(base, resolvedKey).replace(/\\/g, "/");
			if (!rel.startsWith("..") && !path.isAbsolute(rel)) return rel;
		}
		if (existsSync(resolvedKey)) {
			try {
				const realKey = realpathSync(resolvedKey);
				const rel = path.relative(realWeb, realKey).replace(/\\/g, "/");
				if (!rel.startsWith("..") && !path.isAbsolute(rel)) return rel;
			} catch {
				// Fall through to anchor extraction below.
			}
		}
	}
	const marker = "/apps/web/";
	const idx = norm.indexOf(marker);
	return idx >= 0 ? norm.slice(idx + marker.length) : norm.replace(/^\.\//, "");
}

/**
 * Fail closed if merged coverage-final.json drops any untouched included source file.
 */
export function verifyMergedCoverageDenominator({ coverageFile, webRoot }) {
	if (!existsSync(coverageFile)) {
		throw new Error(`merged coverage file missing: ${coverageFile}`);
	}
	let raw;
	try {
		raw = JSON.parse(readFileSync(coverageFile, "utf8"));
	} catch (err) {
		throw new Error(`malformed coverage JSON (${coverageFile}): ${err.message}`);
	}
	if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
		throw new Error("merged coverage JSON must be an object");
	}
	const resolvedWeb = path.resolve(webRoot);
	const realWeb = existsSync(resolvedWeb) ? realpathSync(resolvedWeb) : resolvedWeb;
	const coveredKeys = new Set(Object.keys(raw).map((key) => normalizeCoverageKey(key, resolvedWeb, realWeb)));
	const expectedFiles = collectExpectedCoverageFiles(resolvedWeb);
	if (expectedFiles.length === 0) {
		throw new Error(`no included source files found under ${resolvedWeb}/src`);
	}
	const missing = expectedFiles.filter((file) => !coveredKeys.has(file));
	if (missing.length > 0) {
		const sample = missing.slice(0, 15).join(", ");
		throw new Error(`merged coverage dropped ${missing.length} included source file(s) from denominator: ${sample}`);
	}
	return { expected: expectedFiles.length, covered: coveredKeys.size };
}

function parseFlags(argv) {
	const flags = {};
	for (let i = 0; i < argv.length; i++) {
		const token = argv[i];
		if (!token.startsWith("--")) {
			throw new Error(`unexpected positional argument: ${token}`);
		}
		const key = token.slice(2);
		const value = argv[i + 1];
		if (value === undefined || value.startsWith("--")) {
			throw new Error(`missing value for --${key}`);
		}
		flags[key] = value;
		i++;
	}
	return flags;
}

function runCli() {
	const [mode, ...rest] = process.argv.slice(2);
	const defaultWebRoot = path.resolve(import.meta.dirname, "..");
	try {
		const flags = parseFlags(rest);
		if (mode === "record") {
			const manifest = recordShardManifest({
				blobsDir: flags["blobs-dir"] ?? path.join(defaultWebRoot, ".vitest-reports"),
				manifestsDir: flags["manifests-dir"] ?? path.join(defaultWebRoot, ".vitest-manifests"),
				index: flags.index,
				count: flags.count,
				commit: flags.commit,
			});
			process.stdout.write(`${JSON.stringify(manifest)}\n`);
			return;
		}
		if (mode === "verify-shards") {
			const verified = verifyShardManifests({
				blobsDir: flags["blobs-dir"] ?? path.join(defaultWebRoot, ".vitest-reports"),
				manifestsDir: flags["manifests-dir"] ?? path.join(defaultWebRoot, ".vitest-manifests"),
				count: flags.count,
				commit: flags.commit,
			});
			process.stdout.write(`${JSON.stringify({ verified: verified.length })}\n`);
			return;
		}
		if (mode === "verify-coverage") {
			const res = verifyMergedCoverageDenominator({
				coverageFile: flags.coverage ?? path.join(defaultWebRoot, "coverage/coverage-final.json"),
				webRoot: flags["web-root"] ?? defaultWebRoot,
			});
			process.stdout.write(`${JSON.stringify(res)}\n`);
			return;
		}
		throw new Error(`unknown mode '${mode ?? ""}' (expected record | verify-shards | verify-coverage)`);
	} catch (err) {
		process.stderr.write(`verify-web-shards failed: ${err.message}\n`);
		process.exit(1);
	}
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
	runCli();
}
