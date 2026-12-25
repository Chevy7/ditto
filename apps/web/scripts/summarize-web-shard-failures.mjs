#!/usr/bin/env node

import { appendFileSync, existsSync, lstatSync, mkdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { stripVTControlCharacters } from "node:util";

function parsePositiveInt(raw, name) {
	if (!/^\d+$/.test(String(raw ?? ""))) {
		throw new Error(`invalid integer for ${name}: ${raw}`);
	}
	const val = Number.parseInt(String(raw), 10);
	if (val < 1) {
		throw new Error(`invalid positive integer for ${name}: ${raw}`);
	}
	return val;
}

function escapeGhaData(value) {
	return String(value ?? "")
		.replace(/%/g, "%25")
		.replace(/\r/g, "%0D")
		.replace(/\n/g, "%0A");
}

function escapeGhaProperty(value) {
	return escapeGhaData(value).replace(/:/g, "%3A").replace(/,/g, "%2C");
}

function truncateCodepoints(text, maxChars) {
	const chars = Array.from(String(text ?? ""));
	return chars.length <= maxChars ? chars.join("") : `${chars.slice(0, maxChars).join("")}…`;
}

function normalizeRepoPath(rawFile, repoRoot) {
	const cleaned = String(rawFile ?? "").trim();
	if (!cleaned) return "apps/web";
	const absRepo = path.resolve(repoRoot);
	const resolved = path.isAbsolute(cleaned) ? path.resolve(cleaned) : path.resolve(absRepo, cleaned);
	const rel = path.relative(absRepo, resolved).replace(/\\/g, "/");
	if (!rel.startsWith("..") && !path.isAbsolute(rel)) return rel;
	const norm = cleaned.replace(/\\/g, "/");
	const idx = norm.indexOf("apps/web/");
	return idx >= 0 ? norm.slice(idx) : norm;
}

function inferFailureLine(assertion, rawMessage, relFile) {
	if (Number.isInteger(assertion?.location?.line) && assertion.location.line > 0) {
		return assertion.location.line;
	}
	const candidates = [relFile, relFile.replace(/^apps\/web\//, ""), path.basename(relFile)].filter(Boolean);
	for (const needle of candidates) {
		const escaped = needle.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
		const m = new RegExp(`${escaped}:(\\d+)(?::\\d+)?`).exec(rawMessage);
		if (m) return Number.parseInt(m[1], 10);
	}
	return null;
}

function compactAssertionMessage(rawMessage) {
	const plain = stripVTControlCharacters(String(rawMessage ?? "")).trim();
	if (!plain) return "Test failed without assertion message.";
	const lines = plain
		.split(/\r?\n/)
		.map((ln) => ln.trimEnd())
		.filter((ln) => ln.trim().length > 0);
	return truncateCodepoints(lines.slice(0, 6).join("\n"), 480);
}

function appendSummaryMarkdown(summaryPath, markdown) {
	if (!summaryPath) return;
	mkdirSync(path.dirname(summaryPath), { recursive: true });
	appendFileSync(summaryPath, `${markdown}\n`, "utf8");
}

function loadJsonObjectOrReason(filePath) {
	if (!filePath || !existsSync(filePath)) {
		return { doc: null, reason: `missing JSON results (${filePath || "unset"})` };
	}
	const st = lstatSync(filePath);
	if (st.isSymbolicLink() || !st.isFile()) {
		return { doc: null, reason: `non-regular JSON results path (${filePath})` };
	}
	try {
		const doc = JSON.parse(readFileSync(filePath, "utf8"));
		if (!doc || typeof doc !== "object" || Array.isArray(doc)) {
			return { doc: null, reason: `JSON results root is not an object (${filePath})` };
		}
		return { doc, reason: null };
	} catch (err) {
		return { doc: null, reason: `malformed Vitest JSON results (${filePath}): ${err.message}` };
	}
}

/**
 * Emit actionable failure diagnostics (test file, line, full test name, assertion excerpt,
 * and local repro command) to ``$GITHUB_STEP_SUMMARY`` and GitHub Actions ``::error::`` annotations.
 */
export function summarizeShardFailures({
	resultsFile,
	index,
	count,
	runAttempt = process.env.GITHUB_RUN_ATTEMPT || "1",
	summaryPath = process.env.GITHUB_STEP_SUMMARY || "",
	repoRoot = path.resolve(import.meta.dirname, "../../.."),
}) {
	const idx = parsePositiveInt(index, "--index");
	const total = parsePositiveInt(count, "--count");
	const attempt = parsePositiveInt(runAttempt, "--run-attempt");
	const title = `web-shards (${idx}/${total}, attempt ${attempt})`;
	const failures = [];

	const { doc, reason } = loadJsonObjectOrReason(resultsFile);
	if (!doc) {
		const fallbackMsg = `Vitest shard ${idx}/${total} exited before producing valid JSON results (${reason}); inspect terminal log above.`;
		const markdown = `### Web Coverage Shard ${idx}/${total} Failure Summary (attempt ${attempt})\n\n- **Status:** ${fallbackMsg}\n`;
		const annotations = [`::error title=${escapeGhaProperty(title)}::${escapeGhaData(fallbackMsg)}`];
		appendSummaryMarkdown(summaryPath, markdown);
		return { failures, markdown, annotations };
	}

	for (const suite of Array.isArray(doc.testResults) ? doc.testResults : []) {
		const relFile = normalizeRepoPath(suite?.name, repoRoot);
		const assertions = Array.isArray(suite?.assertionResults) ? suite.assertionResults : [];
		const failedAssertions = assertions.filter((a) => a && a.status === "failed");
		for (const a of failedAssertions) {
			const testName =
				(typeof a.fullName === "string" && a.fullName.trim()) ||
				[...(Array.isArray(a.ancestorTitles) ? a.ancestorTitles : []), a.title].filter(Boolean).join(" > ") ||
				"(unnamed test)";
			const rawMsg = Array.isArray(a.failureMessages) ? a.failureMessages.join("\n") : String(a.failureMessages ?? "");
			const line = inferFailureLine(a, stripVTControlCharacters(rawMsg), relFile);
			failures.push({
				file: relFile,
				line,
				testName,
				message: compactAssertionMessage(rawMsg),
			});
		}
		if (suite?.status === "failed" && failedAssertions.length === 0) {
			const rawSuiteMsg = String(suite?.message ?? "Suite failed during import or setup.");
			const line = inferFailureLine(null, stripVTControlCharacters(rawSuiteMsg), relFile);
			failures.push({
				file: relFile,
				line,
				testName: "(suite setup / collection)",
				message: compactAssertionMessage(rawSuiteMsg),
			});
		}
	}

	const uniqueWebFiles = [...new Set(failures.map((f) => f.file.replace(/^apps\/web\//, "")))];
	const reproCmd =
		uniqueWebFiles.length > 0
			? `pnpm --dir apps/web exec vitest run ${uniqueWebFiles.slice(0, 6).join(" ")}`
			: `pnpm --dir apps/web run test:coverage:shard --shard=${idx}/${total}`;

	const mdLines = [
		`### Web Coverage Shard ${idx}/${total} Failure Summary (attempt ${attempt})`,
		"",
		`- **Failed test cases:** ${failures.length}`,
		`- **Local repro:** \`${reproCmd}\``,
		"",
	];
	const annotations = [];
	for (const item of failures.slice(0, 20)) {
		const loc = item.line ? `${item.file}:${item.line}` : item.file;
		mdLines.push(`- **\`${loc}\`** — ${item.testName}`);
		mdLines.push("  ```text");
		for (const ln of item.message.split("\n")) {
			mdLines.push(`  ${ln}`);
		}
		mdLines.push("  ```");
		const props = [`file=${escapeGhaProperty(item.file)}`];
		if (item.line) props.push(`line=${item.line}`);
		props.push(`title=${escapeGhaProperty(title)}`);
		const oneLineMsg = truncateCodepoints(`${item.testName} — ${item.message.replace(/\s+/g, " ")}`, 360);
		annotations.push(`::error ${props.join(",")}::${escapeGhaData(oneLineMsg)}`);
	}
	if (failures.length === 0) {
		const msg = `Vitest shard ${idx}/${total} exited non-zero without failed test entries in ${resultsFile}; inspect terminal output.`;
		mdLines.push(`- ${msg}`);
		annotations.push(`::error title=${escapeGhaProperty(title)}::${escapeGhaData(msg)}`);
	}
	const markdown = `${mdLines.join("\n")}\n`;
	appendSummaryMarkdown(summaryPath, markdown);
	return { failures, markdown, annotations };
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
	const defaultWebRoot = path.resolve(import.meta.dirname, "..");
	try {
		const flags = parseFlags(process.argv.slice(2));
		const res = summarizeShardFailures({
			resultsFile: flags["results-file"],
			index: flags.index,
			count: flags.count,
			runAttempt: flags["run-attempt"] ?? process.env.GITHUB_RUN_ATTEMPT ?? "1",
			summaryPath: flags["summary-path"] ?? process.env.GITHUB_STEP_SUMMARY ?? "",
			repoRoot: flags["repo-root"] ?? path.resolve(defaultWebRoot, "../.."),
		});
		for (const line of res.annotations) {
			process.stdout.write(`${line}\n`);
		}
	} catch (err) {
		process.stderr.write(`summarize-web-shard-failures failed: ${err.message}\n`);
		process.exit(1);
	}
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
	runCli();
}
