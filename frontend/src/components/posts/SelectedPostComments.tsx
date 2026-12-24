"use client";

import { useRef, useState } from "react";
import { Loader2, MessageSquareText, RefreshCw } from "lucide-react";
import { Card, CardContent } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { apiClient } from "@/lib/api/client";
import type { PostViewModel } from "@/lib/api/adapters";
import { CommentContent, type CommentAttachmentData } from "./CommentContent";

type FacebookComment = {
  id: string;
  message: string | null;
  attachment?: CommentAttachmentData | null;
  permalink?: string | null;
  created_time: string | null;
  author_name: string | null;
};
type CommentResponse = {
  comments: FacebookComment[];
  next_cursor: string | null;
  has_more: boolean;
};

function DiagnosticPage({ post }: { post: PostViewModel }) {
  const [result, setResult] = useState<CommentResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const busy = useRef(false);

  async function fetchPage(cursor: string | null) {
    if (busy.current || post.isDemo) return;
    busy.current = true;
    setLoading(true);
    setError(null);
    try {
      const suffix = cursor ? "?after=" + encodeURIComponent(cursor) : "";
      const page = await apiClient<CommentResponse>("/posts/" + encodeURIComponent(post.id) + "/comments" + suffix);
      // Replace the page instead of accumulating the historical dataset.
      setResult(page);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not fetch live diagnostic.");
    } finally {
      busy.current = false;
      setLoading(false);
    }
  }

  return (
    <Card>
      <CardContent className="p-4 space-y-3">
        <div className="flex flex-wrap gap-2 justify-between items-start">
          <p className="text-sm font-medium">{post.caption || post.providerPostId}</p>
          <div className="flex gap-2">
            <Button size="sm" variant="outline" disabled={loading} onClick={() => fetchPage(null)}>
              {loading ? <Loader2 className="size-3 mr-1 animate-spin" /> : <RefreshCw className="size-3 mr-1" />}
              {result ? "Refresh first live page" : "Fetch one live page"}
            </Button>
            <Button size="sm" variant="outline" disabled={loading || !result?.next_cursor}
              onClick={() => { if (result?.next_cursor) void fetchPage(result.next_cursor); }}>Next live page</Button>
          </div>
        </div>
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        {loading && <p role="status" className="text-xs text-muted-foreground">Requesting one page from Meta...</p>}
        {result && <p className="text-xs text-muted-foreground">{result.comments.length} comments on this diagnostic page{result.has_more ? " · More pages available" : " · End of accessible results"}</p>}
        {result && !result.comments.length && <p className="text-sm text-muted-foreground">No accessible comments in this page.</p>}
        <ol className="divide-y">
          {result?.comments.map((comment) => (
            <li key={comment.id} className="py-3">
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <span className="font-semibold">{comment.author_name || "Facebook user"}</span>
                {comment.created_time && !Number.isNaN(Date.parse(comment.created_time)) &&
                  <time dateTime={comment.created_time} className="text-muted-foreground">{new Date(comment.created_time).toLocaleString()}</time>}
              </div>
              <CommentContent message={comment.message} attachment={comment.attachment} permalink={comment.permalink} />
            </li>
          ))}
        </ol>
      </CardContent>
    </Card>
  );
}

// Advanced diagnostic only. Mounting or choosing a post never contacts Meta.
export function SelectedPostComments({ posts }: { posts: PostViewModel[]; diagnosticOnly?: boolean }) {
  const [selected, setSelected] = useState<string | null>(null);
  const real = posts.filter((post) => !post.isDemo);
  const active = real.find((post) => post.id === selected) ?? real[0];
  if (!active) return null;
  return (
    <section className="space-y-3" aria-label="Live Meta diagnostic">
      <div className="flex flex-wrap justify-between items-center gap-2">
        <h3 className="font-semibold text-base flex items-center gap-2"><MessageSquareText className="size-5" /> Live diagnostic</h3>
        <label className="flex items-center gap-2 text-xs">
          Post
          <select className="max-w-48 rounded-md border bg-background px-2 py-1" value={active.id}
            onChange={(event) => setSelected(event.target.value)}>
            {real.map((post) => <option key={post.id} value={post.id}>{post.caption?.slice(0, 60) || post.providerPostId}</option>)}
          </select>
        </label>
      </div>
      <p className="text-xs text-muted-foreground">One explicitly requested Meta page at a time. Diagnostic results are not persisted or analyzed. Hidden, deleted or restricted content may be unavailable.</p>
      <DiagnosticPage key={active.id} post={active} />
    </section>
  );
}
