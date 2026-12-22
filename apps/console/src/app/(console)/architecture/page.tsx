import type { Metadata } from "next";
import { DocFrame } from "@/components/doc-frame";

export const metadata: Metadata = { title: "Architecture" };
export default function ArchitecturePage() {
  return <DocFrame title="Architecture" description="Layered view of clients, hosting, gateway pipeline, providers and storage." src="/docs/arch.html" />;
}
