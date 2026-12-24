import test from "node:test";
import assert from "node:assert/strict";
import { loginRedirect, isProtectedPath, shouldRedirectUnauthorized } from "../src/lib/sessionRouting.ts";

test("legacy or revoked cookie can never bounce login back to dashboard", () => {
  for (const hasCookie of [true,false]) {
    assert.equal(loginRedirect("/login",hasCookie),null);
    assert.equal(loginRedirect("/register",hasCookie),null);
    assert.equal(shouldRedirectUnauthorized("/login","/auth/me"),false);
  }
  // Simulate backend 401 while an invalid cookie is still present.
  assert.equal(loginRedirect("/dashboard",true),null);
  assert.equal(shouldRedirectUnauthorized("/dashboard","/auth/me"),true);
  assert.equal(loginRedirect("/login",true),null);
});

test("protected pages without cookie still require login", () => {
  for (const path of ["/dashboard","/posts","/scans/123","/cases","/reports","/settings"]) {
    assert.equal(loginRedirect(path,false),"/login?from="+encodeURIComponent(path));
    assert.equal(loginRedirect(path,true),null);
  }
  assert.equal(isProtectedPath("/posts-public"),false);
  assert.equal(loginRedirect("/",false),null);
  assert.equal(shouldRedirectUnauthorized("/dashboard","/auth/login"),false);
  assert.equal(shouldRedirectUnauthorized("/dashboard","/api/auth/logout"),false);
});
