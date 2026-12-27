import { useMemo, useState } from "react";
import { ChevronDown, Search } from "lucide-react";
import { PlatformIcon } from "@/components/PlatformIcon";
import { PlatformStatusBadge } from "@/components/PlatformStatusBadge";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  CONTENT_TYPE_LABELS,
  getPlatformDisabledReason,
  isPlatformSelectable,
  matchesPlatformOrAccountSearch,
  PLATFORM_CATALOG,
  type ContentType,
  type PlatformLiveStatusResponse,
  type PlatformPolicyItem,
} from "@/lib/api";
import type { PlatformResult } from "@/lib/platformResults";

const names = (types: ContentType[]) => types.map((t) => CONTENT_TYPE_LABELS[t] ?? t).join("、");

/** One line per platform in plain words; the rest shows when a line is opened. */
export function PlatformList({
  policies,
  results,
  platformStatus,
}: {
  policies?: Record<string, PlatformPolicyItem>;
  results: Record<string, PlatformResult>;
  platformStatus?: PlatformLiveStatusResponse | null;
}) {
  const [search, setSearch] = useState("");
  const [openKey, setOpenKey] = useState<string | null>(null);

  const rows = useMemo(
    () =>
      PLATFORM_CATALOG.filter(
        (e) => !search.trim() || matchesPlatformOrAccountSearch(search, { platform: e.key }),
      ).map((entry) => {
        const pol = policies?.[entry.key];
        const usable =
          isPlatformSelectable(entry.key, policies) && (pol?.engine_supported ?? entry.engineSupported ?? true);
        return { entry, pol, usable, result: results[entry.key] };
      })
        // The ones you have used come first, the ones that can't post come last.
        .sort((a, b) => Number(b.usable) - Number(a.usable) || Number(Boolean(b.result)) - Number(Boolean(a.result))),
    [policies, results, search],
  );

  return (
    <Card>
      <CardHeader className="flex-row flex-wrap items-center justify-between gap-3 space-y-0 px-5 py-4">
        <CardTitle>能发到哪些平台</CardTitle>
        <div className="relative w-52">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="搜索平台"
            aria-label="搜索平台"
            className="h-8 pl-8 text-xs"
          />
        </div>
      </CardHeader>
      <CardContent className="px-5 pb-3 text-xs">
        {rows.length === 0 && <p className="py-6 text-center text-muted-foreground">没有找到这个平台</p>}
        <ul className="divide-y divide-border/70">
          {rows.map(({ entry, pol, usable, result }) => {
            const types = pol?.supported_content_types ?? entry.supportedContentTypes;
            const drafts = pol?.draft_content_types ?? [];
            const declares = pol?.ai_declaration_content_types ?? [];
            const platformTimed = pol?.supports_platform_schedule
              ? types.filter((t) => pol.scheduled_content_types?.includes(t) ?? true)
              : [];
            const isOpen = openKey === entry.key;
            const community = platformStatus?.enabled ? platformStatus.platforms?.[entry.key] : null;
            return (
              <li key={entry.key}>
                <button
                  type="button"
                  aria-expanded={isOpen}
                  onClick={() => setOpenKey(isOpen ? null : entry.key)}
                  className="flex w-full items-center gap-3 py-2.5 text-left"
                >
                  <PlatformIcon platform={entry.key} size="sm" />
                  <span className="min-w-0 flex-1">
                    <span className="block text-[13px] font-medium">{entry.label}</span>
                    <span className="block truncate text-muted-foreground">
                      {usable
                        ? `能发${names(types)}${drafts.length > 0 ? "，可以存到平台草稿" : ""}`
                        : getPlatformDisabledReason(entry.key, policies) || "暂不支持投稿"}
                    </span>
                  </span>
                  {!usable ? (
                    <Badge variant="outline">暂不支持</Badge>
                  ) : result ? (
                    <Badge variant={result.state === "failing" ? "warning" : "success"}>
                      {result.state === "failing" ? result.label : result.detail}
                    </Badge>
                  ) : (
                    <span className="text-muted-foreground">你还没发过</span>
                  )}
                  <ChevronDown
                    className={`h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform ${isOpen ? "rotate-180" : ""}`}
                  />
                </button>
                {isOpen && usable && (
                  <dl className="mb-3 ml-9 grid grid-cols-[6rem_1fr] gap-y-1.5 rounded-lg bg-surface-subtle/70 px-3 py-2.5">
                    <dt className="text-muted-foreground">定时发布</dt>
                    <dd>
                      {platformTimed.length === 0
                        ? "由这台电脑到点发，电脑和软件要开着"
                        : platformTimed.length === types.length
                          ? "交给平台，到点时不用开电脑"
                          : `${names(platformTimed)}交给平台，其他由这台电脑到点发`}
                    </dd>
                    <dt className="text-muted-foreground">平台草稿</dt>
                    <dd>{drafts.length > 0 ? `${names(drafts)}可以先存草稿` : "本软件还没接入"}</dd>
                    <dt className="text-muted-foreground">AI 内容声明</dt>
                    <dd>{declares.length > 0 ? `${names(declares)}会自动勾选` : "本软件还没接入，要自己在平台上勾"}</dd>
                    {result?.state === "failing" && (
                      <>
                        <dt className="text-muted-foreground">在这台电脑上</dt>
                        <dd>{result.detail}</dd>
                      </>
                    )}
                    {community && community.status !== "no_data" && (
                      <>
                        <dt className="text-muted-foreground">大家的情况</dt>
                        <dd>
                          <PlatformStatusBadge entry={community} />
                        </dd>
                      </>
                    )}
                  </dl>
                )}
              </li>
            );
          })}
        </ul>
      </CardContent>
    </Card>
  );
}
