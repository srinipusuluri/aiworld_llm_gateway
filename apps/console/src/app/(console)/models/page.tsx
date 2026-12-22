"use client";
import { useState } from "react";
import { Badge, Card, DataTable, PageHeader, QueryBoundary, statusTone, Tabs, Td } from "@/components/ui";
import { useApi } from "@/lib/api";
import { fmtCompact } from "@/lib/format";
import type { ModelConfigOut } from "@/lib/types";
import type { ProviderStatus, RouteAlias } from "@/lib/types";

type Tab = "models" | "routes" | "providers";

export default function ModelsPage() {
  const [tab, setTab] = useState<Tab>("models");
  const models = useApi<ModelConfigOut[]>("/admin/models");
  const routes = useApi<RouteAlias[]>("/admin/routes");
  const providers = useApi<ProviderStatus[]>("/admin/providers");
  return (
    <>
      <PageHeader title="Models and routing" description="Registry of model aliases, route aliases with fallbacks, and provider health." />
      <Tabs value={tab} onChange={setTab} tabs={[{ id: "models", label: "Models" }, { id: "routes", label: "Routes" }, { id: "providers", label: "Providers" }]} />
      <Card className="[&>div]:p-0">
        {tab === "models" && (
          <QueryBoundary q={models} isEmpty={(d) => d.length === 0}>
            {(d) => (
              <DataTable head={["Alias", "Provider", "Model ID", "Context", "$ in / out per 1k", "Capabilities", "Fallbacks", "Circuit", "Status"]}>
                {d.map((m) => (
                  <tr key={m.alias}>
                    <Td className="font-medium">{m.alias}{m.tags.includes("private") && <span className="ml-1.5"><Badge tone="brand">private</Badge></span>}</Td>
                    <Td>{m.provider}{!m.provider_configured && <span className="ml-1.5"><Badge tone="warn">no key</Badge></span>}</Td>
                    <Td><code className="font-mono text-xs">{m.model_id}</code></Td>
                    <Td>{fmtCompact(m.context_window)}</Td>
                    <Td className="font-mono text-xs">{m.input_cost_per_1k} / {m.output_cost_per_1k}</Td>
                    <Td><div className="flex gap-1">{Object.entries(m.capabilities).filter(([, v]) => v).map(([k]) => <Badge key={k}>{k}</Badge>)}</div></Td>
                    <Td>{m.fallbacks.join(", ") || "-"}</Td>
                    <Td><Badge tone={statusTone(m.circuit_state)}>{m.circuit_state}</Badge></Td>
                    <Td><Badge tone={m.enabled ? "ok" : "neutral"}>{m.enabled ? "enabled" : "disabled"}</Badge></Td>
                  </tr>
                ))}
              </DataTable>
            )}
          </QueryBoundary>
        )}
        {tab === "routes" && (
          <QueryBoundary q={routes} isEmpty={(d) => d.length === 0}>
            {(d) => (
              <DataTable head={["Route", "Strategy", "Targets (in order)", "Description"]}>
                {d.map((r) => (
                  <tr key={r.alias}>
                    <Td className="font-medium">{r.alias}</Td><Td><Badge>{r.strategy}</Badge></Td>
                    <Td>{r.targets.map((t, i) => <span key={t}>{i > 0 && <span className="mx-1 text-subtle">&rarr;</span>}<code className="font-mono text-xs">{t}</code></span>)}</Td>
                    <Td className="text-subtle">{r.description ?? "-"}</Td>
                  </tr>
                ))}
              </DataTable>
            )}
          </QueryBoundary>
        )}
        {tab === "providers" && (
          <QueryBoundary q={providers} isEmpty={(d) => d.length === 0}>
            {(d) => (
              <DataTable head={["Provider", "Configured", "Enabled", "Base URL", "Circuit", "Failures", "Open until"]}>
                {d.map((p) => (
                  <tr key={p.name}>
                    <Td className="font-medium">{p.name}</Td>
                    <Td><Badge tone={p.configured ? "ok" : "warn"}>{p.configured ? "yes" : "no key"}</Badge></Td>
                    <Td>{p.enabled ? "yes" : "no"}</Td>
                    <Td><code className="font-mono text-xs">{p.base_url ?? "default"}</code></Td>
                    <Td><Badge tone={statusTone(p.circuit.state)}>{p.circuit.state}</Badge></Td>
                    <Td>{p.circuit.failures}</Td>
                    <Td>{p.circuit.open_until ? new Date(p.circuit.open_until * 1000).toLocaleTimeString() : "-"}</Td>
                  </tr>
                ))}
              </DataTable>
            )}
          </QueryBoundary>
        )}
      </Card>
    </>
  );
}
