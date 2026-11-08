import { useEffect, useState } from "react";

/** 极简 hash 路由。6 屏不值得引入文件式路由 + 生成器插件。
 *
 * 形态：`#/` · `#/t/5` · `#/t/5?a=call%409` · `#/t/5/frames` ·
 * `#/t/5/network?seq=12` · `#/mcp` · `#/health`
 * hash 的好处是静态托管（FastAPI 直接 serve dist）零 fallback 配置。
 */
export interface Route {
  screen: "traces" | "inspector" | "frames" | "network" | "mcp" | "health";
  traceId: number;
  params: URLSearchParams;
}

function parse(hash: string): Route {
  const raw = hash.replace(/^#/, "") || "/";
  const [pathname, query] = raw.split("?");
  const params = new URLSearchParams(query ?? "");
  const seg = (pathname ?? "/").split("/").filter(Boolean);

  if (seg.length === 0) return { screen: "traces", traceId: 0, params };
  if (seg[0] === "health") return { screen: "health", traceId: 0, params };
  if (seg[0] === "mcp") return { screen: "mcp", traceId: 0, params };
  if (seg[0] === "t") {
    const traceId = Number(seg[1] ?? 0) || 0;
    const screen =
      seg[2] === "frames" ? "frames" : seg[2] === "network" ? "network" : "inspector";
    return { screen, traceId, params };
  }
  return { screen: "traces", traceId: 0, params };
}

export function useRoute(): Route {
  const [route, setRoute] = useState<Route>(() => parse(window.location.hash));

  useEffect(() => {
    const onChange = () => setRoute(parse(window.location.hash));
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);

  return route;
}

export function navigate(to: string): void {
  if (window.location.hash === to) return;
  window.location.hash = to;
}

export function href(route: string): string {
  return `#${route}`;
}
