/**
 * Backward-compatible API barrel assembling modular clients under ``./api/*``.
 * OpenAPI-generated schema types live in ``./api/generated.ts``.
 */

import { accountsApi } from "./api/accounts";
import { publishingApi } from "./api/publishing";
import { workspaceApi } from "./api/workspace";

export * from "./api/types";
export { apiRequest, getDaemonConnection, resetDaemonConnectionCache, subscribeEvents } from "./api/http";
export { API_ROUTES, type ApiRouteEntry } from "./api/generated";
export { accountsApi, publishingApi, workspaceApi };

export const sauApi = {
  ...workspaceApi,
  ...accountsApi,
  ...publishingApi,
};
