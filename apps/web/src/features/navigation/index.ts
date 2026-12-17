export { DomainIcon } from "./components/domain-icon";
export { useNavigationStore } from "./navigation.store";
export {
	captureScrollTopByPane,
	type PushTrailFrameInput,
	restoreTrailFrameDom,
	type TrailFrame,
	useNavigationTrailStore,
} from "./trail.store";
export type { Domain, DomainId, DomainSubNavItem } from "./types";
export { DOMAINS, getDomainConfig } from "./types";
