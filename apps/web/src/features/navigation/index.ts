export { DomainIcon } from "./components/domain-icon";
export { useNavigationStore } from "./stores/navigation-store";
export {
	captureScrollTopByPane,
	type PushTrailFrameInput,
	restoreTrailFrameDom,
	type TrailFrame,
	useNavigationTrailStore,
} from "./stores/trail-store";
export type { Domain, DomainId, DomainSubNavItem } from "./types";
export { DOMAINS, getDomainConfig } from "./types";
