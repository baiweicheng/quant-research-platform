import { useEffect, useRef } from "react";
import * as echarts from "echarts/core";
import { LineChart } from "echarts/charts";
import {
  GridComponent,
  TooltipComponent,
  AriaComponent,
} from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";
import { money, percent, points, shortDate } from "./api";

echarts.use([
  LineChart,
  GridComponent,
  TooltipComponent,
  AriaComponent,
  CanvasRenderer,
]);

export default function MonitorChart({
  days,
  series,
  unit = "percent",
  underwater = false,
}: {
  days: string[];
  series: { name: string; values: (number | null)[] }[];
  unit?: "percent" | "points" | "dollars";
  underwater?: boolean;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const format = (n: number) =>
    unit === "dollars" ? money(n) : unit === "points" ? points(n) : percent(n);
  useEffect(() => {
    const chart = echarts.init(ref.current!);
    const colors = underwater ? ["#a55436"] : ["#17775e", "#4866b4"];
    chart.setOption({
      animation: false,
      aria: { enabled: true },
      color: colors,
      grid: { top: 16, left: 8, right: 20, bottom: 16, containLabel: true },
      xAxis: {
        type: "category",
        boundaryGap: false,
        data: days,
        axisLabel: {
          hideOverlap: true,
          formatter: (v: string) => shortDate(v).replace(/, \d{4}/, ""),
        },
      },
      yAxis: {
        type: "value",
        axisLabel: {
          formatter: (x: number) =>
            unit === "dollars"
              ? money(x)
              : Number((x * 100).toFixed(3)) +
                (unit === "points" ? " pp" : "%"),
        },
        splitLine: { lineStyle: { color: "#ebf0ed" } },
      },
      tooltip: {
        trigger: "axis",
        confine: true,
        valueFormatter: (v: number) => (v == null ? "Unavailable" : format(v)),
      },
      series: series.map(({ name, values }, i) => ({
        type: "line",
        name,
        data: values,
        showSymbol: days.length === 1,
        connectNulls: false,
        lineStyle: { width: 2, type: i ? "dashed" : "solid" },
        areaStyle: underwater ? { opacity: 0.12 } : undefined,
      })),
    });
    const observer = new ResizeObserver(() => chart.resize());
    observer.observe(ref.current!);
    return () => {
      observer.disconnect();
      chart.dispose();
    };
  }, [days, series, unit, underwater]);
  return (
    <div className="monitor-plot">
      <div className="legend">
        {series.map((s) => (
          <span key={s.name}>
            <i />
            {s.name} {s.values.at(-1) != null ? format(s.values.at(-1)!) : "—"}
          </span>
        ))}
      </div>
      <div
        ref={ref}
        role="img"
        aria-label={
          series.map((s) => s.name).join(" and ") +
          ", " +
          days[0] +
          " to " +
          days.at(-1)
        }
      />
    </div>
  );
}
