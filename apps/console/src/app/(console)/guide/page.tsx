import type { Metadata } from "next";
import { DocFrame } from "@/components/doc-frame";

export const metadata: Metadata = { title: "Guide & FAQ" };
export default function GuidePage() {
  return <DocFrame title="User Guide & FAQ" description="Quickstart, concepts, console tour, recipes, reference and FAQ." src="/docs/guide.html" />;
}
