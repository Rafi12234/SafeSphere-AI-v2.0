import { shouldRedirectUnauthorized } from "../sessionRouting";

let redirectingToLogin = false;

export class ApiError extends Error {
  constructor(
    public status: number,
    public message: string,
    public data?: unknown
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export async function apiClient<T>(
  endpoint: string,
  options: RequestInit = {}
): Promise<T> {
  const url = endpoint.startsWith("/api") ? endpoint : `/api${endpoint}`;

  const response = await fetch(url, {
    ...options,
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      ...options.headers,
    },
  });

  let data: unknown;
  try {
    data = await response.json();
  } catch {
    data = null;
  }

  if (response.status === 401) {
    // Concurrent protected queries may all return 401. Navigate once; the
    // login route is always reachable even if an old cookie is still present.
    if (typeof window !== "undefined" && !redirectingToLogin &&
        shouldRedirectUnauthorized(window.location.pathname, endpoint)) {
      redirectingToLogin = true;
      window.location.replace("/login?reason=session_expired");
    }
    const message =
      data && typeof data === "object" && "detail" in data
        ? String((data as { detail: unknown }).detail)
        : "Unauthorized";
    throw new ApiError(401, message, data);
  }

  if (!response.ok) {
    const message =
      data && typeof data === "object" && "detail" in data
        ? String((data as { detail: unknown }).detail)
        : `Request failed with status ${response.status}`;
    throw new ApiError(response.status, message, data);
  }

  return data as T;
}
