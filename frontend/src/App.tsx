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
