import { useQuery } from "@tanstack/react-query";
import { factorLabQueries } from "../queries/factor-lab-queries";

export function useFactorCatalog() {
	return useQuery(factorLabQueries.catalog());
}
