import { Image as ImageIcon, MessageSquare } from "lucide-react";
import type { PostProgress } from "./preparationAction";

export function PostProgressSummary({ progress, advanced }: { progress: PostProgress; advanced: boolean }) {
  const mediaComments =
    progress.by_type.image +
    progress.by_type.gif +
    progress.by_type.video +
    progress.by_type.mixed;

  return (
    <div className="ss-panel-enter flex flex-wrap items-center gap-x-5 gap-y-2 py-1" aria-label="Saved content summary">
      <div className="inline-flex items-center gap-2 text-sm">
        <MessageSquare className="size-4 text-muted-foreground" />
        <span><strong className="tabular-nums">{progress.available_unique.toLocaleString()}</strong> comments available</span>
      </div>
      {mediaComments > 0 && (
        <div className="inline-flex items-center gap-2 text-sm text-muted-foreground">
          <ImageIcon className="size-4" />
          <span><strong className="tabular-nums text-foreground">{mediaComments.toLocaleString()}</strong> with media</span>
        </div>
      )}
      {advanced && (
        <span className="text-xs text-muted-foreground">
          {progress.versioned_unique.toLocaleString()} saved versions
        </span>
      )}
    </div>
  );
}
