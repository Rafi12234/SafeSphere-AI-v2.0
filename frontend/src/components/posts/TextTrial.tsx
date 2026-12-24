"use client";

import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { apiClient } from "@/lib/api/client";
import { Button } from "@/components/ui/button";
import { buildStoredPath, initialNavigation, nextNavigation, previousNavigation } from "./storedCommentPaging";
import { textSelection, type SavedText } from "./realAnalysisState";

type Page = { comments: SavedText[]; next_cursor: string | null };

export function TextTrial({ postId, onStarted }: { postId: string; onStarted: () => void }) {
  const [nav, setNav] = useState(initialNavigation);
  const [selected, setSelected] = useState<string[]>([]);
  const [confirmed, setConfirmed] = useState(false);
  const page = useQuery({
    queryKey: ["ingestion", "review-text", postId, nav.cursor],
    queryFn: () => apiClient<Page>(buildStoredPath(postId, "text", nav.cursor)),
    gcTime: 0, retry: false, refetchOnWindowFocus: false,
  });
  const rows = page.data?.comments ?? [];
  const selection = textSelection(rows, selected);
  const launch = useMutation({
    mutationFn: () => apiClient("/analysis/posts/" + postId + "/start", {
      method: "POST",
      body: JSON.stringify({ cap_usd: "0", free_content_confirmed: confirmed, selection }),
    }),
    onSuccess: () => { reset(); onStarted(); },
  });
  function reset() {
    setSelected([]);
    setConfirmed(false);
  }
  const next = page.data?.next_cursor;
  return <section className="space-y-3 rounded-md border p-3 text-sm" aria-label="Review saved text">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h4 className="font-semibold">Choose saved text for Gemini</h4>
      <Button size="sm" variant="outline" disabled={page.isFetching || launch.isPending}
        onClick={() => { reset(); void page.refetch(); }}>Reload text</Button>
    </div>
    <p className="text-xs text-muted-foreground">Choose up to 20 comments on this page. Media and mixed comments are excluded. Changing pages clears your selection.</p>
    {page.isLoading && <p role="status">Loading text…</p>}
    {page.error && <p role="alert">{page.error.message}</p>}
    {page.data && !rows.length && <p>Fetch comments first or choose another post with text comments.</p>}
    <div className="max-h-64 overflow-auto divide-y">
      {rows.map(row => {
        const key = row.id + "/" + row.content_version;
        const picked = selected.includes(key);
        return <label key={key} className="flex items-start gap-2 py-2">
          <input type="checkbox" className="mt-1" checked={picked}
            disabled={launch.isPending || (!picked && selected.length >= 20) || row.source_status !== "available" || !row.message?.trim()}
            onChange={() => {
              setConfirmed(false);
              setSelected(picked ? selected.filter(k => k !== key) : [...selected, key]);
            }} />
          <span className="whitespace-pre-wrap break-words min-w-0">{row.message}</span>
        </label>;
      })}
    </div>
    {(next || nav.back.length > 0) && <div className="flex gap-2">
      <Button size="sm" variant="outline" disabled={!nav.back.length || launch.isPending}
        onClick={() => { reset(); setNav(previousNavigation(nav)); }}>Previous</Button>
      <Button size="sm" variant="outline" disabled={!next || launch.isPending}
        onClick={() => { if (next) { reset(); setNav(nextNavigation(nav, next)); } }}>Next</Button>
    </div>}
    <p className="text-xs text-muted-foreground">Google may review and use unpaid inputs to improve its products. Author details, post captions and reply context stay local. A flagged result can create a private report containing original evidence.</p>
    <label className="flex items-start gap-2">
      <input type="checkbox" className="mt-1" checked={confirmed} disabled={!selection.length || launch.isPending}
        onChange={e => setConfirmed(e.target.checked)} />
      I reviewed these exact versions, have permission to send them to unpaid Gemini and confirm the text contains no personal, confidential or sensitive information.
    </label>
    <Button size="sm" disabled={launch.isPending || !confirmed || !selection.length || page.isFetching}
      onClick={() => launch.mutate()}>{launch.isPending ? "Starting…" : "Start Analysis (" + selection.length + ")"}</Button>
    {launch.error && <p role="alert" className="text-destructive">{launch.error.message}</p>}
  </section>;
}
