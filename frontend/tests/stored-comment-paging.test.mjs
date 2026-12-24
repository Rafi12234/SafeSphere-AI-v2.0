import test from "node:test";
import assert from "node:assert/strict";
import { buildStoredPath, buildStatusPath, initialNavigation, nextNavigation, previousNavigation, MAX_BACK } from "../src/components/posts/storedCommentPaging.ts";

test("saved reads target only ingestion endpoints and use bounded filters/cursors", () => {
  const url = new URL(buildStoredPath("post/id", "gif", "opaque+/="), "https://test.invalid");
  assert.equal(url.pathname, "/ingestion/posts/post%2Fid/comments");
  assert.equal(url.searchParams.get("limit"), "50");
  assert.equal(url.searchParams.get("content_type"), "gif");
  assert.equal(url.searchParams.get("cursor"), "opaque+/=");
  const status = new URL(buildStatusPath(["a", "b"]), "https://test.invalid");
  assert.equal(status.pathname, "/ingestion/posts/status");
  assert.deepEqual(status.searchParams.getAll("post_ids"), ["a", "b"]);
});

test("navigation retains only bounded cursor history even after 20000 pages", () => {
  let state = initialNavigation();
  for (let index = 1; index <= 20000; index++) state = nextNavigation(state, String(index));
  assert.equal(state.cursor, "20000");
  assert.equal(state.back.length, MAX_BACK);
  state = previousNavigation(state);
  assert.equal(state.cursor, "19999");
  assert.equal(state.back.length, MAX_BACK - 1);
  assert.deepEqual(previousNavigation(initialNavigation()), initialNavigation());
});
