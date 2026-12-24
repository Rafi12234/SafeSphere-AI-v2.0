// Pure bounded navigation and DB-only API paths; independently tested in CI.
export const FILTERS = [
  { value: "all", label: "All types" },
  { value: "text", label: "Text" },
  { value: "image", label: "Image" },
  { value: "gif", label: "GIF" },
  { value: "video", label: "Video" },
  { value: "mixed", label: "Mixed" },
  { value: "unknown", label: "Unknown" },
] as const;
export type ContentFilter = typeof FILTERS[number]["value"];
type Cursor = string | null;
type Navigation = { cursor: Cursor; back: Cursor[] };
export const MAX_BACK = 20;
export function initialNavigation(): Navigation { return { cursor: null, back: [] }; }
export function nextNavigation(current: Navigation, cursor: string): Navigation {
  return { cursor, back: [...current.back, current.cursor].slice(-MAX_BACK) };
}
export function previousNavigation(current: Navigation): Navigation {
  if (!current.back.length) return current;
  return { cursor: current.back[current.back.length - 1], back: current.back.slice(0, -1) };
}
export function buildStoredPath(postId: string, filter: ContentFilter, cursor: Cursor): string {
  const query = new URLSearchParams({ limit: "50", content_type: filter });
  if (cursor) query.set("cursor", cursor);
  return "/ingestion/posts/" + encodeURIComponent(postId) + "/comments?" + query.toString();
}
export function buildStatusPath(postIds: string[]): string {
  const query = new URLSearchParams();
  for (const id of postIds) query.append("post_ids", id);
  return "/ingestion/posts/status?" + query.toString();
}
