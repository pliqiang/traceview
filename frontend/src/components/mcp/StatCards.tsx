import { Activity, CalendarDays, CalendarRange, Layers } from "lucide-react";

import type { McpStatsPeriods } from "@/lib/api/types";
import { num } from "@/lib/format";

/**
 * 顶部三张 KPI 卡（照参考页 `ant-statistic` 的内容，不照它的浅色外皮）。
 *
 * ## 为什么这三张卡不吃窗口参数
 *
 * 参考页的三张卡是「总调用 / 本月累计 / 本周累计」——它们回答的是
 * **"这套东西总共被用了多少"**，不属于任何一个观察窗口。如果让它们跟着
 * 下面的窗口一起变，那么「切到 1 小时」时顶部会变成一个很小的数，
 * 读者会以为"总量掉了"。所以数据直接取 `periods`（后端全量口径）。
 *
 * ## 为什么要多一张「涉及方法」
 *
 * 参考页第三张是「本周累计」，我们把它换成了「窗口内涉及方法数」——
 * 不是抄不全，而是这一屏的核心问题是"哪些方法在被用"，
 * 只有次数没有方法数会让上面一排数字悬空。
 *
 * 四张卡按 `auto-fit` 排列：窄屏自动折成 2×2，不写死断点。
 */
export function StatCards({
  periods,
  methodsUsed,
  methodsTotal,
  windowCalls,
  identityCount,
}: {
  periods: McpStatsPeriods;
  /** 当前窗口内有调用的方法数。 */
  methodsUsed: number;
  /** 已注册的方法总数。 */
  methodsTotal: number;
  /** 当前窗口内的调用次数（用来说明"下面那几张卡看的是这个数"）。 */
  windowCalls: number;
  /** `identity` 的种数（default/oauth/anonymous 里有几个出现过）。 */
  identityCount: number;
}) {
  return (
    <div className="grid grid-cols-[repeat(auto-fit,minmax(180px,1fr))] gap-2.5">
      <StatCard
        icon={<Activity className="h-3.5 w-3.5" />}
        tone="var(--primary)"
        label="总调用次数"
        value={num(periods.total)}
        foot={`表内全部记录 · 窗口内 ${num(windowCalls)}`}
      />
      <StatCard
        icon={<CalendarDays className="h-3.5 w-3.5" />}
        tone="var(--success)"
        label="本日累计"
        value={num(periods.today)}
        foot="本地今日 00:00 起"
      />
      <StatCard
        icon={<CalendarRange className="h-3.5 w-3.5" />}
        tone="var(--mark)"
        label="本周累计"
        value={num(periods.week)}
        foot="本地本周一 00:00 起"
      />
      <StatCard
        icon={<Layers className="h-3.5 w-3.5" />}
        tone="var(--info)"
        label="涉及方法"
        value={`${methodsUsed} / ${methodsTotal}`}
        foot={`窗口内被调用 · 身份 ${identityCount} 种`}
      />
    </div>
  );
}

function StatCard({
  icon,
  tone,
  label,
  value,
  foot,
}: {
  icon: React.ReactNode;
  tone: string;
  label: string;
  value: string;
  foot: string;
}) {
  return (
    <div className="rounded-xl border border-border bg-card px-3 py-2.5">
      <div className="flex items-center gap-1.5">
        <span style={{ color: tone }}>{icon}</span>
        <span className="text-2xs text-muted-foreground">{label}</span>
      </div>
      <div className="mono mt-1 text-2xl leading-none font-semibold text-foreground">{value}</div>
      <div className="mt-1 truncate text-2xs text-faint-foreground" title={foot}>
        {foot}
      </div>
    </div>
  );
}
