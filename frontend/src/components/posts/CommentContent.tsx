"use client";

import { useState } from "react";

export type CommentAttachmentData = {
  provider_type: string;
  media_type: string;
  preview_url: string | null;
  source_url: string | null;
  playback_url?: string | null;
  capture_status?: string;
  stored_media?: boolean;
  target_url: string | null;
  target_id: string | null;
  width: number | null;
  height: number | null;
};

type CommentContentProps = {
  message: string | null;
  attachment?: CommentAttachmentData | null;
  permalink?: string | null;
  stored?: boolean;
};

function AttachmentPreview({ attachment, stored }: { attachment: CommentAttachmentData; stored?: boolean }) {
  const [failed, setFailed] = useState(false);
  const [videoError, setVideoError] = useState<number | null>(null);
  const [gifFailed, setGifFailed] = useState(false);
  const { media_type: type, source_url: source, preview_url: preview } = attachment;
  const imageUrl = type === "gif" ? (!gifFailed && source) || preview : preview || (type === "image" ? source : null);
  const playback = attachment.playback_url || source;
  const playable = type === "video" && playback && videoError === null;
  const videoStatus = type !== "video" ? "" : !playback ? " · source unavailable" :
    videoError !== null ? " · embedded playback failed" : "";
  const videoErrorMessage = videoError === 2 ? "Network error while loading video." :
    videoError === 3 ? "The browser could not decode the video." :
    videoError === 4 ? "The browser could not load a supported video source." :
    "The video could not be played in this view.";
  const label = type === "gif" ? "GIF" : type === "image" ? "Image" : type === "video" ? "Video" : "Media attachment";
  return (
    <div className="mt-2 space-y-2">
      <p className="text-xs font-medium">{label}{attachment.stored_media ? " · Saved media" : stored ? " · Temporary or unavailable source" : ""}{videoStatus}{type === "gif" && (!source || gifFailed) ? " · preview only" : ""}</p>
      {playable ? (
        <video src={playback || undefined} poster={preview || undefined} controls playsInline preload="none" className="max-h-80 max-w-full rounded-md border" onError={(event) => setVideoError(event.currentTarget.error?.code ?? 0)} />
      ) : imageUrl && !failed ? (
        // eslint-disable-next-line @next/next/no-img-element -- signed provider URLs expire and must not be optimized/cached by Next
        <img src={imageUrl} alt={label + " from Facebook comment"} loading="lazy" referrerPolicy="no-referrer" className="max-h-80 max-w-full rounded-md border object-contain" onError={() => { if (type === "gif" && source && source !== preview && !gifFailed && preview) setGifFailed(true); else setFailed(true); }} />
      ) : (
        <p className="text-xs text-muted-foreground">Media preview unavailable or expired. {attachment.stored_media ? "The saved file could not be read." : stored ? "Open the original comment; uncaptured sources may expire." : "Refresh the live page or open the original comment."}</p>
      )}
      {type === "video" && source && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <a href={source} target="_blank" rel="noopener noreferrer" className="text-xs underline underline-offset-2">Play video in new tab</a>
          {videoError !== null && (
            <button type="button" className="text-xs underline underline-offset-2" onClick={() => setVideoError(null)}>Retry embedded playback</button>
          )}
        </div>
      )}
      {type === "video" && videoError !== null && (
        <p role="status" className="text-xs text-muted-foreground">{videoErrorMessage} (Media error {videoError}). {attachment.stored_media ? "The private stored file could not be played." : stored ? "The temporary source may have expired." : "Refresh the live page for a new source URL."}</p>
      )}
      {type === "video" && !source && (
        <p className="text-xs text-muted-foreground">No usable video source is currently available.</p>
      )}
      {attachment.target_url && (
        <a href={attachment.target_url} target="_blank" rel="noopener noreferrer" className="text-xs underline underline-offset-2">Open attachment</a>
      )}
    </div>
  );
}

export function CommentContent({ message, attachment, permalink, stored }: CommentContentProps) {
  return (
    <>
      {message?.trim() ? <p className="text-sm mt-1 whitespace-pre-wrap break-words">{message}</p> :
        !attachment && <p className="text-sm mt-1 text-muted-foreground">[No accessible text or attachment]</p>}
      {attachment && <AttachmentPreview key={(attachment.playback_url || attachment.source_url || "") + (attachment.preview_url || "")} attachment={attachment} stored={stored} />}
      {permalink && <a href={permalink} target="_blank" rel="noopener noreferrer" className="block mt-2 text-xs underline underline-offset-2">View original Facebook comment</a>}
    </>
  );
}
