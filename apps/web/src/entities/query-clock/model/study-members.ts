import { useEffect, useMemo, useState } from "react";

/** Factor research and Strategy Studio compare the same sorted instrument IDs. */
export function useStudyMembers(ids: readonly number[] | null | undefined) {
	const members = useMemo(() => (ids?.length ? [...ids].sort((a, b) => a - b).join(",") : ""), [ids]);
	const digest = useMemberDigest(members);
	return { members, digest };
}

/** The snapshot holds a bounded fingerprint, never a second copy of every security. */
function useMemberDigest(members: string) {
	const [result, setResult] = useState<{ members: string; digest: string | null } | null>(null);
	useEffect(() => {
		if (!members) return;
		let active = true;
		const compute = async () => {
			const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(members));
			return Array.from(new Uint8Array(bytes), (byte) => byte.toString(16).padStart(2, "0")).join("");
		};
		void compute().then(
			(digest) => {
				if (active) setResult({ members, digest });
			},
			() => {
				if (active) setResult({ members, digest: null });
			},
		);
		return () => {
			active = false;
		};
	}, [members]);
	return !members ? null : result?.members === members ? result.digest : undefined;
}
