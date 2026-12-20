"use client";

import { useEffect, useRef } from "react";
import { echarts, type ECharts, type EChartsCoreOption } from "@/lib/echarts";

interface EChartBoxProps {
  option: EChartsCoreOption;
  height?: number;
  className?: string;
}

export function EChartBox({ option, height = 280, className = "" }: EChartBoxProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<ECharts | null>(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const chart = echarts.init(el, undefined, { renderer: "canvas" });
    chartRef.current = chart;

    const observer = new ResizeObserver(() => {
      chart.resize();
    });
    observer.observe(el);

    return () => {
      observer.disconnect();
      chart.dispose();
      chartRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (!chartRef.current) return;
    chartRef.current.setOption(option, { notMerge: true, lazyUpdate: false });
  }, [option]);

  return (
    <div
      ref={containerRef}
      style={{ height }}
      className={`w-full min-w-0 ${className}`}
    />
  );
}
