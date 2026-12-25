"use client";

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Database, Loader2, RefreshCw } from "lucide-react";
import { apiClient } from "@/lib/api/client";
import type { PostViewModel } from "@/lib/api/adapters";
import { CommentContent, type CommentAttachmentData } from "./CommentContent";
import { AuthorMetadataPanel, type AuthorMetadata } from "./AuthorMetadataPanel";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { preparationAction, preparationLabel, isActive, canPrepare, runOwnsPost, pollingInterval, type PostProgress } from "./preparationAction";
import { PostProgressSummary } from "./PostProgressSummary";
import { RealAnalysisPanel, CommentAssessment } from "./RealAnalysisPanel";
import { FILTERS, buildStoredPath, buildStatusPath, nextNavigation, previousNavigation, initialNavigation, type ContentFilter } from "./storedCommentPaging";

type Job = {
  id: string;
  sync_mode: "history" | "window";
  coverage: "exhausted" | "bounded" | "incomplete" | null;
  cursor_restarts: number;
  pages_fetched: number;
  comments_fetched: number;
  comments_new: number | null;
  comments_changed: number | null;
  comments_unchanged: number | null;
};
type SyncStatus = {
  post_id: string;
  status: "not_imported" | "pending" | "running" | "retry" | "completed" | "failed" | "cancelled";
  last_checkpoint_at: string | null;
  last_success_at: string | null;
  last_window_success_at?: string | null;
  schedule?: { enabled: boolean; interval_minutes: number; page_budget: number; next_due_at: string } | null;
  last_error: string | null;
  job: Job | null;
  progress?: PostProgress;
};
type StoredComment = {
  id: string;
  message: string | null;
  attachment?: CommentAttachmentData | null;
  permalink?: string | null;
  author_name: string | null;
  author?: AuthorMetadata | null;
  created_time: string | null;
  content_type: string;
  content_version: number;
  source_status: string;
};
type StoredPage = {
  comments: StoredComment[];
  has_more: boolean;
  next_cursor: string | null;
  enabled: boolean;
};
function SavedCommentBrowser({ postId, state, advanced }: { postId: string; state?: SyncStatus; advanced: boolean }) {
  const [filter, setFilter] = useState<ContentFilter>("all");
  const [navigation, setNavigation] = useState(initialNavigation);
  const page = useQuery({
    queryKey: ["ingestion", "saved", postId, filter, navigation.cursor,
      navigation.cursor === null ? state?.last_checkpoint_at : null,
      navigation.cursor === null ? state?.progress?.statistics_updated_at : null],
    queryFn: () => apiClient<StoredPage>(buildStoredPath(postId, filter, navigation.cursor)),
    // One displayed 50-row page; inactive pages are discarded, not accumulated.
    gcTime: 0,
    retry: 1,
    refetchOnWindowFocus: false,
  });
  const items = page.data?.comments ?? [];

  function refresh() {
    if (navigation.cursor === null) void page.refetch();
    else setNavigation(initialNavigation());
  }

  return (
    <section aria-label="Saved comments" className="space-y-3 border-t pt-3">
      <div className="flex flex-wrap gap-3 items-center justify-between">
        <div>
          <h4 className="text-sm font-medium">Saved comments</h4>
          <p className="text-xs text-muted-foreground">Review the original comment and any saved media.</p>
        </div>
        <div className="flex gap-2 items-center">
          <label htmlFor={"comment-type-" + postId} className="text-xs">Type</label>
          <select id={"comment-type-" + postId} value={filter}
            className="rounded-md border bg-background px-2 py-1 text-xs"
            onChange={(event) => {
              setFilter(event.target.value as ContentFilter);
              setNavigation(initialNavigation());
            }}>
            {FILTERS.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
          </select>
          <Button size="sm" variant="outline" disabled={page.isFetching} onClick={refresh}>
            <RefreshCw className="size-3 mr-1" /> Refresh
          </Button>
        </div>
      </div>
      {page.isLoading && <p role="status" className="text-xs text-muted-foreground">Loading saved comments...</p>}
      {page.error && <p role="alert" className="text-xs text-destructive">{page.error.message}</p>}
      {page.data && !page.data.enabled && <p role="status" className="text-xs text-muted-foreground">Saved comments are disabled.</p>}
      {page.data?.enabled && !items.length && (
        <p className="text-xs text-muted-foreground">{filter !== "all"
          ? "No saved comments of this type on this page."
          : "No comments saved yet. Prepare comments to retrieve them."}</p>
      )}
      <ol className="divide-y">
        {items.map((comment) => (
          <li key={comment.id} className="py-3 text-sm">
            <div className="flex flex-wrap items-baseline gap-2">
              <span className="text-xs font-medium">{comment.author_name || "Facebook user"}</span>
              {comment.created_time && !Number.isNaN(Date.parse(comment.created_time)) && (
                <span className="text-xs text-muted-foreground">{new Date(comment.created_time).toLocaleString()}</span>
              )}
              {(comment.content_type !== "text" || comment.source_status !== "available" || advanced) && <span className="text-xs text-muted-foreground">{comment.content_type === "mixed" ? "Text + media" : comment.content_type === "text" ? "" : comment.content_type.toUpperCase()}{advanced && comment.content_version ? " · v" + comment.content_version : ""}{comment.source_status !== "available" ? " · " + comment.source_status : ""}</span>}
            </div>
            {advanced && comment.author && <AuthorMetadataPanel key={comment.author.id} author={comment.author} />}
            <CommentContent message={comment.message} attachment={comment.attachment} permalink={comment.permalink} stored />
            {state?.progress?.analysis && <CommentAssessment jobId={state.progress.analysis.job_id} commentId={comment.id} version={comment.content_version} /> }
          </li>
        ))}
      </ol>
      <div className="flex flex-wrap items-center justify-between gap-2 border-t pt-3">
        <span className="text-xs text-muted-foreground">Showing {items.length} comments</span>
        <div className="flex gap-2">
          <Button variant="outline" size="sm" disabled={page.isFetching || navigation.back.length === 0}
            onClick={() => setNavigation(previousNavigation)}>Previous</Button>
          <Button variant="outline" size="sm" disabled={page.isFetching || !page.data?.next_cursor}
            onClick={() => {
              const cursor = page.data?.next_cursor;
              if (cursor) setNavigation((current) => nextNavigation(current, cursor));
            }}>Next 50</Button>
        </div>
      </div>
    </section>
  );
}

export function PersistentCommentsPanel({ posts }: { posts: PostViewModel[] }) {
  const queryClient = useQueryClient();
  const [selected, setSelected] = useState<string | null>(null);
  const [confirmRefresh, setConfirmRefresh] = useState(false);
  const [advanced, setAdvanced] = useState(false);
  const realPosts = posts.filter((post) => !post.isDemo);
  const ids = realPosts.map((post) => post.id).sort();
  const activeId = realPosts.some((post) => post.id === selected) ? selected : null;
  const { data, isLoading, error } = useQuery({
    queryKey: ["ingestion", "selected-status", ids],
    queryFn: () => apiClient<{ enabled: boolean; posts: SyncStatus[]; window_enabled?: boolean; scheduler_enabled?: boolean }>(buildStatusPath(ids)),
    enabled: ids.length > 0,
    refetchInterval: (query) => pollingInterval(query.state.data?.posts ?? []),
    refetchOnWindowFocus: true,
    gcTime: 0,
    retry: 1,
  });
  const enqueue = useMutation({
    mutationFn: ({ postIds, mode }: { postIds: string[]; mode: "history" | "window" }) => apiClient("/ingestion/jobs", {
      method: "POST", body: JSON.stringify({ post_ids: postIds, mode, page_budget: 3 }),
    }),
    onSuccess: () => {
      setConfirmRefresh(false);
      void queryClient.invalidateQueries({ queryKey: ["ingestion", "selected-status"] });
    },
  });
  const scheduleMutation = useMutation({
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) => apiClient("/ingestion/posts/" + encodeURIComponent(id) + "/schedule", {
      method: "PUT", body: JSON.stringify({ enabled, interval_minutes: 60, page_budget: 3 }),
    }),
    onSuccess: () => { void queryClient.invalidateQueries({ queryKey: ["ingestion", "selected-status"] }); },
  });
  const states = new Map(data?.posts.map((post) => [post.post_id, post]));
  const notImported = ids.filter((id) => states.get(id)?.status === "not_imported" && canPrepare(states.get(id)));
  const refreshable = ids.filter((id) => {
    const state = states.get(id);
    return state && state.status !== "not_imported" && canPrepare(state);
  });
  const windowIds = refreshable.filter((id) => !!states.get(id)?.last_success_at);
  const action = preparationAction(ids, data?.posts ?? [], !!data?.window_enabled);
  const busyCount = (data?.posts ?? []).filter(post => isActive(post.status) && !runOwnsPost(post)).length;
  if (!ids.length) return <p className="text-xs text-muted-foreground">Demo posts do not have saved real Facebook comments.</p>;
  return (
    <section id="selected-posts" className="space-y-3 border rounded-lg p-4 bg-card scroll-mt-4" aria-label="Selected post comments">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="max-w-2xl">
          <h3 className="text-base font-semibold flex items-center gap-2"><Database className="size-4" /> Selected posts</h3>
          <p className="text-xs text-muted-foreground mt-1">Saved comments, media and AI results for your selected posts.</p>
          {busyCount > 0 && <p role="status" className="text-xs text-muted-foreground mt-1">{busyCount} post(s) retrieving comments in the background. You can leave this page.</p>}
        </div>
        {action && <Button size="sm" disabled={isLoading || !data?.enabled || enqueue.isPending}
          onClick={() => enqueue.mutate({postIds:action.postIds,mode:action.mode})}>
          {enqueue.isPending ? <Loader2 className="size-4 animate-spin mr-2" /> : <Database className="size-4 mr-2" />}
          {action.mode === "history" ? "Fetch comments" : "Check for updates"}{action.postIds.length > 1 ? " (" + action.postIds.length + ")" : ""}
        </Button>}
      </div>
      {!isLoading && data && !data.enabled && <p role="note" className="text-xs text-amber-700 dark:text-amber-300">Comment retrieval is unavailable. Contact your workspace operator.</p>}
      {isLoading && <p role="status" className="text-xs text-muted-foreground">Checking saved comments...</p>}
      {error && <p role="alert" className="text-xs text-destructive">Could not load comment status: {error.message}</p>}
      {enqueue.error && <p role="alert" className="text-xs text-destructive">{enqueue.error.message}</p>}
      {data?.enabled && realPosts.map((post) => {
        const state = states.get(post.id);
        const job = state?.job;
        return (
          <Card key={post.id}>
            <CardContent className="p-3 space-y-2">
              <div className="flex flex-wrap gap-2 justify-between items-center">
                <div className="min-w-0 flex-1">
                  <p className="text-sm line-clamp-1">{post.caption || post.providerPostId}</p>
                  <p className="text-xs text-muted-foreground">{preparationLabel(state)}</p>
                  {state?.schedule?.enabled && !runOwnsPost(state) && <p className="text-xs text-muted-foreground">Automatic limited updates enabled</p>}
                  {state?.last_error && <p role="alert" className="text-xs text-destructive">{state.last_error}</p>}
                  {advanced && <>
                    {job && <p className="text-xs text-muted-foreground">{job.sync_mode} · {job.pages_fetched} API pages · {job.comments_fetched} observations · {job.coverage ?? "unknown coverage"}</p>}
                    {job?.comments_new != null && <p className="text-xs text-muted-foreground">New: {job.comments_new} · changed: {job.comments_changed} · unchanged: {job.comments_unchanged}</p>}
                    {state?.last_success_at && <p className="text-xs text-muted-foreground">Last historical retrieval: {new Date(state.last_success_at).toLocaleString()}</p>}
                    {state?.last_window_success_at && <p className="text-xs text-muted-foreground">Last bounded refresh: {new Date(state.last_window_success_at).toLocaleString()}</p>}
                    {state?.schedule?.enabled && <p className="text-xs text-muted-foreground">Every {state.schedule.interval_minutes} min · next due {new Date(state.schedule.next_due_at).toLocaleString()}</p>}
                  </>}
                </div>
                {advanced && !runOwnsPost(state) && (data.scheduler_enabled && state?.last_success_at || state?.schedule?.enabled) && <Button size="sm" variant="outline" disabled={scheduleMutation.isPending}
                  onClick={() => scheduleMutation.mutate({ id: post.id, enabled: !state?.schedule?.enabled })}>{state?.schedule?.enabled ? "Disable schedule" : "Enable hourly refresh"}</Button>}
                <Button variant="outline" size="sm" aria-expanded={activeId === post.id}
                  onClick={() => setSelected(activeId === post.id ? null : post.id)}>{activeId === post.id ? "Hide comments" : "View comments"}</Button>
              </div>
              {state?.progress && <PostProgressSummary progress={state.progress} advanced={advanced} />}
              <RealAnalysisPanel postId={post.id} run={state?.progress?.analysis} preparing={!!state && isActive(state.status) && !runOwnsPost(state)} />
              {activeId === post.id && <SavedCommentBrowser key={post.id} postId={post.id} state={state} advanced={advanced} />}
            </CardContent>
          </Card>
        );
      })}
      <div className="border-t pt-2">
        <Button size="sm" variant="ghost" aria-expanded={advanced} onClick={() => {setAdvanced(value=>!value);setConfirmRefresh(false);}}>
          {advanced ? "Hide more options" : "More options"}
        </Button>
        {advanced && <div className="space-y-2 mt-2">
          <p className="text-xs text-muted-foreground">Diagnostic controls for limited provider-order updates and full history. A limited check can miss changes; absence does not prove deletion. These actions do not run AI.</p>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="outline" disabled={!data?.enabled || enqueue.isPending || !notImported.length}
              onClick={() => enqueue.mutate({ postIds: notImported, mode: "history" })}>Import new selections ({notImported.length})</Button>
            <Button size="sm" variant="outline" disabled={!data?.window_enabled || enqueue.isPending || !windowIds.length}
              onClick={() => enqueue.mutate({ postIds: windowIds, mode: "window" })}>Refresh bounded window ({windowIds.length})</Button>
            <Button size="sm" variant="outline" disabled={!data?.enabled || enqueue.isPending || !refreshable.length}
              onClick={() => setConfirmRefresh(value => !value)}>Refresh history ({refreshable.length})</Button>
          </div>
          {confirmRefresh && <div className="border rounded-md p-3 space-y-2">
            <p className="text-xs">Request another full historical retrieval for {refreshable.length} post(s)? This may be expensive on large posts.</p>
            <div className="flex gap-2">
              <Button size="sm" disabled={enqueue.isPending || !refreshable.length} onClick={() => enqueue.mutate({postIds:refreshable,mode:"history"})}>Confirm historical refresh</Button>
              <Button size="sm" variant="ghost" onClick={() => setConfirmRefresh(false)}>Cancel</Button>
            </div>
          </div>}
          {scheduleMutation.error && <p role="alert" className="text-xs text-destructive">{scheduleMutation.error.message}</p>}
        </div>}
      </div>
    </section>
  );
}
