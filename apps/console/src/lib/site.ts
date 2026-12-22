// Single source of truth for branding strings. Change NEXT_PUBLIC_OWNER_NAME (or the fallback) in one place.
export const OWNER_NAME: string = process.env.NEXT_PUBLIC_OWNER_NAME || "Srini";
export const PRODUCT_NAME = "LLM Gateway";
export const currentYear = (): number => new Date().getFullYear();

export const DOC_LINKS = [
  { key: "architecture", label: "Architecture", route: "/architecture", file: "/docs/arch.html" },
  { key: "use-cases", label: "Use cases", route: "/use-cases", file: "/docs/use-case-code-walkthrough.html" },
  { key: "guide", label: "Guide & FAQ", route: "/guide", file: "/docs/guide.html" },
  { key: "api", label: "API docs", route: "/docs/guide.html#reference", file: "/docs/guide.html#reference" },
] as const;
