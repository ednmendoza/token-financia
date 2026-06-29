import { useEffect, useState } from "react";
import { fetchSourceMix } from "@/lib/api";
import { fmtNum } from "@/lib/format";
import { Zap, Cable } from "lucide-react";

export default function SourceMixCard({ days = 7 }) {
  const [rows, setRows] = useState([]);

  useEffect(() => {
    let alive = true;
    const tick = () =>
      fetchSourceMix(days).then((r) => alive && setRows(r)).catch(() => {});
    tick();
    const t = setInterval(tick, 15000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, [days]);

  const total = rows.reduce((s, r) => s + (r.events || 0), 0) || 1;
  const api = rows.find((r) => r.source === "API") || { events: 0, tokens: 0 };
  const otel = rows.find((r) => r.source === "OTEL") || { events: 0, tokens: 0 };
  const apiPct = (api.events / total) * 100;
  const otelPct = (otel.events / total) * 100;

  return (
    <div className="surface p-5">
      <div className="flex items-baseline justify-between">
        <div>
          <div className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500">
            Source mix
          </div>
          <div className="font-heading text-xl font-bold mt-1">API vs OTEL</div>
        </div>
        <div className="text-[11px] font-mono text-slate-500">last {days}d</div>
      </div>

      <div className="mt-4 flex h-3 w-full overflow-hidden border border-slate-200">
        <div title={`API · ${fmtNum(api.events)} events`} style={{ width: `${apiPct}%`, background: "#94a3b8" }} />
        <div title={`OTEL · ${fmtNum(otel.events)} events`} style={{ width: `${otelPct}%`, background: "#0D3D2E" }} />
      </div>

      <div className="grid grid-cols-2 gap-4 mt-4">
        <div>
          <div className="flex items-center gap-1.5 text-[10px] uppercase tracking-[0.18em] font-bold text-slate-500">
            <Cable size={11} className="text-slate-500" /> API
          </div>
          <div className="kpi-number text-2xl mt-1.5">{fmtNum(api.events)}</div>
          <div className="text-[11px] font-mono text-slate-500 mt-1">
            {apiPct.toFixed(0)}% · {fmtNum(api.tokens)} tok
          </div>
        </div>
        <div>
          <div className="flex items-center gap-1.5 text-[10px] uppercase tracking-[0.18em] font-bold text-slate-500">
            <Zap size={11} className="text-[#0D3D2E]" /> OTEL
          </div>
          <div className="kpi-number text-2xl mt-1.5">{fmtNum(otel.events)}</div>
          <div className="text-[11px] font-mono text-slate-500 mt-1">
            {otelPct.toFixed(0)}% · {fmtNum(otel.tokens)} tok
          </div>
        </div>
      </div>
    </div>
  );
}
