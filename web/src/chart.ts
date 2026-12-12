import {
  Chart,
  type ChartDataset,
  Filler,
  LinearScale,
  LineController,
  LineElement,
  LogarithmicScale,
  PointElement,
  ScatterController,
  Tooltip,
} from "chart.js";
import { pct, usd } from "./format";

const AXIS = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 0 });

Chart.register(LineController, ScatterController, LineElement, PointElement, LinearScale, LogarithmicScale, Tooltip, Filler);

/** Read a design token so charts never carry their own colours. */
function token(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

export interface Series {
  label: string;
  points: { x: number; y: number }[];
  color: "accent" | "loss" | "warn" | "muted";
  fill?: boolean;
  dashed?: boolean;
}

const COLORS = { accent: "--color-accent", loss: "--color-loss", warn: "--color-warn", muted: "--color-muted" };

/** Loss-vs-size line chart on a log x axis, with an optional marker at the current size. */
export class SizeChart {
  private chart: Chart;

  constructor(canvas: HTMLCanvasElement, series: Series[], xLabel: string) {
    const rule = token("--color-rule");
    const muted = token("--color-muted");
    const mono = token("--font-mono");
    const datasets: ChartDataset<"line" | "scatter", { x: number; y: number }[]>[] = series.map((s) => {
      const c = token(COLORS[s.color]);
      return {
        type: "line" as const,
        label: s.label,
        data: s.points,
        borderColor: c,
        backgroundColor: s.fill ? token("--color-loss-wash") : c,
        fill: s.fill ? "origin" : false,
        borderWidth: 2,
        borderDash: s.dashed ? [4, 4] : [],
        pointRadius: 0,
        pointHoverRadius: 4,
        tension: 0, // straight segments between modelled points: a smoothed line can overshoot them
      };
    });
    datasets.push({
      type: "scatter" as const,
      label: "marker",
      data: [],
      pointRadius: 6,
      pointHoverRadius: 6,
      pointBackgroundColor: token("--color-accent"),
      pointBorderColor: token("--color-paper"),
      pointBorderWidth: 3,
    });

    this.chart = new Chart(canvas, {
      type: "line",
      data: { datasets },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? false : { duration: 300 },
        interaction: { mode: "index", intersect: false },
        scales: {
          x: {
            type: "logarithmic",
            title: { display: true, text: xLabel, color: muted, font: { family: mono, size: 11 } },
            grid: { color: rule },
            border: { color: rule },
            ticks: {
              color: muted,
              font: { family: mono, size: 11 },
              maxRotation: 0,
              autoSkip: true,
              callback: (v) => {
                const n = Number(v);
                const lead = n / 10 ** Math.floor(Math.log10(n));
                return [1, 2, 5].includes(Math.round(lead)) ? "$" + AXIS.format(n) : "";
              },
            },
          },
          y: {
            min: 0,
            title: { display: true, text: "you lose", color: muted, font: { family: mono, size: 11 } },
            grid: { color: rule },
            border: { color: rule },
            ticks: { color: muted, font: { family: mono, size: 11 }, callback: (v) => pct(Number(v), 0) },
          },
        },
        plugins: {
          tooltip: {
            filter: (item) => item.dataset.label !== "marker",
            backgroundColor: token("--color-paper-3"),
            borderColor: rule,
            borderWidth: 1,
            titleFont: { family: mono },
            bodyFont: { family: mono },
            callbacks: {
              title: (items) => `sell ${usd(items[0].parsed.x ?? 0)}`,
              label: (item) => ` ${item.dataset.label}: ${pct(item.parsed.y)}`,
            },
          },
        },
      },
    });
  }

  setMarker(x: number | null, y: number | null): void {
    const marker = this.chart.data.datasets[this.chart.data.datasets.length - 1];
    marker.data = x != null && y != null ? [{ x, y }] : [];
    this.chart.update("none");
  }

  destroy(): void {
    this.chart.destroy();
  }
}

/** Interpolate a value at `x` on a log-x curve (clamped to its ends). */
export function interpolate(points: { x: number; y: number }[], x: number): number {
  if (!points.length) return 0;
  if (x <= points[0].x) return points[0].y * (x / points[0].x); // loss -> 0 as size -> 0
  for (let i = 1; i < points.length; i++) {
    const a = points[i - 1];
    const b = points[i];
    if (x <= b.x) {
      const t = (Math.log(x) - Math.log(a.x)) / (Math.log(b.x) - Math.log(a.x));
      return a.y + t * (b.y - a.y);
    }
  }
  return points[points.length - 1].y;
}
