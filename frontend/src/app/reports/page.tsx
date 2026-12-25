"use client";
import { useState } from "react";
import Link from "next/link";
import { AppShell } from "@/components/dashboard/AppShell";
import { EvidenceCasesPanel } from "@/components/posts/EvidenceCasesPanel";
import { useConnections, useMe } from "@/lib/api/queries";

function Reports({ pageId, role }: { pageId: string; role?: string }) {
  const [selected, setSelected] = useState<string | null>(null);
  return <div className="space-y-4">
    <p className="text-sm text-muted-foreground">
      Open a case and preview a report version to download its PDF. Drafts require human review.
      {" "}<Link href="/cases" className="underline">View incidents</Link>
    </p>
    <EvidenceCasesPanel pageId={pageId} role={role} selected={selected} onSelect={setSelected} />
  </div>;
}

export default function ReportsPage() {
  const connections = useConnections();
  const me = useMe();
  const page = connections.data?.pages.find(p => p.selected && p.status === "connected");
  return <AppShell title="Reports">
    {connections.isLoading ? <p>Checking selected Page…</p> :
      connections.error ? <p role="alert">{connections.error.message}</p> :
      !page || page.isDemo ? <p><Link href="/dashboard" className="underline">Select an authorized Facebook Page</Link> to view evidence reports.</p> :
      <Reports key={page.id} pageId={page.id} role={me.data?.role} />}
  </AppShell>;
}
