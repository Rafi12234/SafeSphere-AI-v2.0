import { NextResponse, type NextRequest } from "next/server";
import { loginRedirect } from "./lib/sessionRouting";

export function proxy(request: NextRequest) {
  const target = loginRedirect(request.nextUrl.pathname, request.cookies.has("safesphere_session"));
  return target ? NextResponse.redirect(new URL(target, request.url)) : NextResponse.next();
}

export const config = {
  matcher: [
    "/dashboard/:path*",
    "/posts/:path*",
    "/scans/:path*",
    "/cases/:path*",
    "/reports/:path*",
    "/copilot/:path*",
    "/billing/:path*",
    "/settings/:path*",
  ],
};
