#!/usr/bin/env node

import { existsSync } from "node:fs";
import * as fsp from "node:fs/promises";
import path from "node:path";
import { Generator, getConfig } from "@tanstack/router-generator";

const checkMode = process.argv.includes("--check");
const root = process.cwd();
const config = getConfig({ quoteStyle: "double", semicolons: true }, root);

if (!checkMode) {
	await new Generator({ config, root }).run();
	process.exit(0);
}

const generatedPath = path.isAbsolute(config.generatedRouteTree)
	? config.generatedRouteTree
	: path.resolve(root, config.generatedRouteTree);

if (!existsSync(generatedPath)) {
	console.error(
		"apps/web/src/routeTree.gen.ts is missing / out of date; acquire integrator lease and run `pnpm --dir apps/web run routes:generate`.",
	);
	process.exit(1);
}

const attemptedWrites = [];
const virtualWrites = new Map();

const readOnlyFs = {
	stat: async (filePath) => {
		if (virtualWrites.has(filePath)) {
			return {
				mtimeMs: BigInt(Date.now()),
				mode: 0o100644,
				uid: process.getuid ? process.getuid() : 0,
				gid: process.getgid ? process.getgid() : 0,
			};
		}
		const res = await fsp.stat(filePath, { bigint: true });
		return {
			mtimeMs: res.mtimeMs,
			mode: Number(res.mode),
			uid: Number(res.uid),
			gid: Number(res.gid),
		};
	},
	readFile: async (filePath) => {
		if (virtualWrites.has(filePath)) {
			return {
				stat: { mtimeMs: BigInt(Date.now()) },
				fileContent: virtualWrites.get(filePath),
			};
		}
		try {
			const fileHandle = await fsp.open(filePath, "r");
			const stat = await fileHandle.stat({ bigint: true });
			const fileContent = (await fileHandle.readFile()).toString();
			await fileHandle.close();
			return { stat, fileContent };
		} catch (err) {
			if (typeof err === "object" && err !== null && "code" in err && err.code === "ENOENT") {
				return "file-not-existing";
			}
			throw err;
		}
	},
	writeFile: async (filePath, content) => {
		attemptedWrites.push(filePath);
		virtualWrites.set(filePath, content);
	},
	rename: async (_oldPath, newPath) => {
		attemptedWrites.push(newPath);
	},
	chmod: async () => {},
	chown: async () => {},
};

class ReadOnlyCheckGenerator extends Generator {
	getGeneratedRouteTreePath() {
		return generatedPath;
	}

	getTempFileName(filePath) {
		return path.join(this.config.tmpDir, `check-${path.basename(filePath)}`);
	}

	async safeFileWrite(opts) {
		attemptedWrites.push(opts.filePath);
		virtualWrites.set(opts.filePath, opts.newContent);
		return {
			mtimeMs: BigInt(Date.now()),
			mode: 0o100644,
			uid: process.getuid ? process.getuid() : 0,
			gid: process.getgid ? process.getgid() : 0,
		};
	}
}

const generator = new ReadOnlyCheckGenerator({
	config,
	root,
	writeRouteFiles: true,
	fs: readOnlyFs,
});
await generator.run();

if (attemptedWrites.length > 0) {
	const drifted = [...new Set(attemptedWrites.map((filePath) => path.relative(root, filePath)))].join(", ");
	console.error(
		`Route tree / route files are out of date (${drifted}); acquire integrator lease and run \`pnpm --dir apps/web run routes:generate\`.`,
	);
	process.exit(1);
}
