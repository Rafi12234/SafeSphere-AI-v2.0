// Cookie presence is a routing hint, never proof of authentication.
const PROTECTED = ["/dashboard", "/posts", "/scans", "/cases", "/reports", "/copilot", "/billing", "/settings"];

export function isProtectedPath(pathname: string): boolean {
  return PROTECTED.some((prefix) => pathname === prefix || pathname.startsWith(prefix + "/"));
}

export function loginRedirect(pathname: string, hasCookie: boolean): string | null {
  // Login/register MUST remain reachable with an expired, revoked or legacy cookie.
  return !hasCookie && isProtectedPath(pathname) ? "/login?from=" + encodeURIComponent(pathname) : null;
}

export function shouldRedirectUnauthorized(pathname: string, endpoint: string): boolean {
  return isProtectedPath(pathname) && !/^\/(?:api\/)?auth\/(?:login|register|logout)(?:\?|$)/.test(endpoint);
}
