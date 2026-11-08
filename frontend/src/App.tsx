import { useEffect } from "react";

import { rememberLastTraceId } from "@/lib/memory";
import { useRoute } from "@/lib/router";
import { Frames } from "@/screens/Frames";
import { Health } from "@/screens/Health";
import { Inspector } from "@/screens/Inspector";
import { Mcp } from "@/screens/Mcp";
import { Network } from "@/screens/Network";
import { Pages } from "@/screens/Pages";
import { Traces } from "@/screens/Traces";

export function App() {
  const route = useRoute();

  /**
   * 「操作详情」记住最后一次打开的那份 trace。
   *
   * 写在这一个地方而不是 Inspector：frames / network 也是"打开了某份
   * trace"，从深链进来同样该被记住。放在 App 上，所有 `#/t/<id>` 路由
   * 都会经过它，不会漏。
   */
  useEffect(() => {
    if (route.traceId > 0) rememberLastTraceId(route.traceId);
  }, [route.traceId]);

  if (route.screen === "health") return <Health />;
  if (route.screen === "mcp") return <Mcp />;
  if (route.screen === "pages") return <Pages />;
  if (route.screen === "inspector") {
    return <Inspector key={`i${route.traceId}`} traceId={route.traceId} />;
  }
  if (route.screen === "frames") {
    return <Frames key={`f${route.traceId}`} traceId={route.traceId} />;
  }
  if (route.screen === "network") {
    return <Network key={`n${route.traceId}`} traceId={route.traceId} />;
  }
  return <Traces />;
}
