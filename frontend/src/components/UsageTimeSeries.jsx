import {
  ResponsiveContainer,
  AreaChart,
  Area,
  XAxis,
  YAxis,
  Tooltip,
  CartesianGrid,
  Legend,
} from "recharts";
import { fmtDay, fmtNum } from "@/lib/format";

const COLORS = {
  Sonnet: "#002FA7",
  Opus: "#05050A",
  Haiku: "#94A3B8",
};

const CustomTooltip = ({ active, payload, label }) => {
  if (!active || !payload || !payload.length) return null;
  return (
    <div className="bg-white border border-slate-300 p-3 text-xs shadow-sm">
      <div className="font-mono font-bold mb-1">{label}</div>
      {payload.map((p) => (
        <div key={p.dataKey} className="flex items-center justify-between gap-4">
          <span className="flex items-center gap-2">
            <span style={{ background: p.color, width: 8, height: 8, display: "inline-block" }} />
            {p.dataKey}
          </span>
          <span className="font-mono font-bold">{fmtNum(p.value)}</span>
        </div>
      ))}
    </div>
  );
};

export default function UsageTimeSeries({ data }) {
  const series = (data || []).map((d) => ({ ...d, day: fmtDay(d.day) }));
  return (
    <div className="surface p-5 h-full">
      <div className="flex items-baseline justify-between mb-4">
        <div>
          <div className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500">Daily tokens by model</div>
          <div className="font-heading text-xl font-bold mt-1">Utilization timeline</div>
        </div>
        <div className="text-xs font-mono text-slate-500">last 14d</div>
      </div>
      <div style={{ width: "100%", height: 280, minHeight: 280 }}>
        <ResponsiveContainer>
          <AreaChart data={series} margin={{ top: 8, right: 16, bottom: 0, left: -8 }}>
            <defs>
              {Object.entries(COLORS).map(([k, v]) => (
                <linearGradient id={`g-${k}`} key={k} x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor={v} stopOpacity={0.22} />
                  <stop offset="100%" stopColor={v} stopOpacity={0.02} />
                </linearGradient>
              ))}
            </defs>
            <CartesianGrid strokeDasharray="2 4" stroke="#e2e8f0" vertical={false} />
            <XAxis dataKey="day" tick={{ fontSize: 11, fontFamily: "JetBrains Mono", fill: "#64748b" }} axisLine={{ stroke: "#cbd5e1" }} tickLine={false} />
            <YAxis tick={{ fontSize: 11, fontFamily: "JetBrains Mono", fill: "#64748b" }} axisLine={false} tickLine={false} tickFormatter={fmtNum} />
            <Tooltip content={<CustomTooltip />} cursor={{ stroke: "#94a3b8", strokeDasharray: "2 3" }} />
            <Legend wrapperStyle={{ fontSize: 11, fontFamily: "JetBrains Mono", color: "#64748b" }} iconType="square" />
            <Area type="linear" dataKey="Sonnet" stackId="1" stroke={COLORS.Sonnet} strokeWidth={1.25} fill="url(#g-Sonnet)" />
            <Area type="linear" dataKey="Opus" stackId="1" stroke={COLORS.Opus} strokeWidth={1.25} fill="url(#g-Opus)" />
            <Area type="linear" dataKey="Haiku" stackId="1" stroke={COLORS.Haiku} strokeWidth={1.25} fill="url(#g-Haiku)" />
          </AreaChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
}
