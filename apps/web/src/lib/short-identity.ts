/** Shorten SHA-256 digests for display while retaining the surrounding identity. */
export function shortIdentity(value: string): string {
	return value.replace(
		/(?<![a-f0-9])[a-f0-9]{64}(?![a-f0-9])/giu,
		(digest) => `${digest.slice(0, 12)}…${digest.slice(-8)}`,
	);
}
