"use client";

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiClient } from "@/lib/api/client";
import { Button } from "@/components/ui/button";

export type AuthorMetadata = {
  id: string;
  identity_quality: string;
  profile_status: string;
  avatar_url: string | null;
  profile_checked_at: string | null;
  manual_profile_url: string | null;
  manual_profile_provenance: string | null;
  manual_profile_recorded_at: string | null;
};

export function AuthorMetadataPanel({ author }: { author: AuthorMetadata }) {
  const [open, setOpen] = useState(false);
  const [url, setUrl] = useState("");
  const [attested, setAttested] = useState(false);
  const cache = useQueryClient();
  const path = "/authors/" + encodeURIComponent(author.id);
  const query = useQuery({
    queryKey: ["author-metadata", author.id],
    queryFn: () => apiClient<{ author: AuthorMetadata; enrichment_enabled: boolean }>(path),
    enabled: open,
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
  });
  const current = query.data?.author ?? author;
  const refresh = useMutation({
    mutationFn: () => apiClient(path + "/refresh", { method: "POST" }),
    onSuccess: () => { void cache.invalidateQueries({ queryKey: ["author-metadata", author.id] }); },
  });
  const manual = useMutation({
    mutationFn: (value: string | null) => apiClient(path + "/manual-profile", {
      method: "PUT", body: JSON.stringify({ url: value, attested }),
    }),
    onSuccess: () => { setUrl(""); setAttested(false); void cache.invalidateQueries({ queryKey: ["author-metadata", author.id] }); },
  });
  return (
    <div className="mt-1 space-y-2">
      <Button size="sm" variant="ghost" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        {open ? "Hide author metadata" : "Author metadata"}
      </Button>
      {open && <div className="rounded-md border p-3 space-y-2 text-xs">
        <p>Provider-scoped author record; not a verified real-world identity or universal Facebook ID.</p>
        {query.error && <p role="alert" className="text-destructive">{query.error.message}</p>}
        {current.avatar_url && (
          // eslint-disable-next-line @next/next/no-img-element -- temporary authorized CDN URL
          <img src={current.avatar_url} referrerPolicy="no-referrer" loading="lazy" alt="Provider-returned author avatar" className="size-10 rounded-full object-cover" />
        )}
        <p>Provider metadata: {current.profile_status}</p>
        {query.data?.enrichment_enabled && <Button size="sm" variant="outline" disabled={refresh.isPending}
          onClick={() => refresh.mutate()}>Check permitted avatar</Button>}
        {refresh.error && <p role="alert" className="text-destructive">{refresh.error.message}</p>}
        {current.manual_profile_url && (
          <p>Manually supplied, not identity-verified: <a href={current.manual_profile_url} target="_blank" rel="noopener noreferrer" className="underline">Open recorded link</a></p>
        )}
        <label className="block">Optional manually supplied Facebook profile URL
          <input type="url" className="block w-full rounded border bg-background p-1.5 mt-1" value={url}
            onChange={(event) => setUrl(event.target.value)} placeholder="https://www.facebook.com/..." />
        </label>
        <label className="flex items-start gap-2"><input type="checkbox" checked={attested} onChange={(event) => setAttested(event.target.checked)} />
          I supplied this link myself; it is not proof of the comment author's identity.</label>
        <div className="flex gap-2">
          <Button size="sm" variant="outline" disabled={!url.trim() || !attested || manual.isPending}
            onClick={() => manual.mutate(url.trim())}>Record link</Button>
          {current.manual_profile_url && <Button size="sm" variant="ghost" disabled={manual.isPending}
            onClick={() => manual.mutate(null)}>Remove link</Button>}
        </div>
        {manual.error && <p role="alert" className="text-destructive">{manual.error.message}</p>}
      </div>}
    </div>
  );
}
