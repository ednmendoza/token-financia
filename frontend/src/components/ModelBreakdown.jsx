import { fmtNum, fmtUSD } from "@/lib/format";

const COLORS = {
  Sonnet: "#0D3D2E",
  Opus: "#0F1F1A",
  Haiku: "#94A3B8",
};

export default function ModelBreakdown({ data }) {
  const total = (data || []).reduce((s, d) => s + d.tokens, 0) || 1;
  return (
    <div className="surface p-5 h-full">
      <div>
        <div className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500">Model mix</div>
        <div className="font-heading text-xl font-bold mt-1">Spend distribution</div>
      </div>

      <div className="mt-5 flex h-3 w-full overflow-hidden border border-slate-200">
        {(data || []).map((d) => (
          <div
            key={d.model}
            title={`${d.model} — ${fmtNum(d.tokens)} tokens`}
            style={{
              width: `${(d.tokens / total) * 100}%`,
              background: COLORS[d.family] || "#cbd5e1",
            }}
          />
        ))}
      </div>

      <div className="mt-5 space-y-3">
        {(data || []).map((d) => (
          <div key={d.model} className="flex items-center justify-between text-sm">
            <div className="flex items-center gap-3 min-w-0">
              <span
                className="w-2.5 h-2.5 shrink-0"
                style={{ background: COLORS[d.family] || "#cbd5e1" }}
              />
              <div className="min-w-0">
                <div className="font-mono text-xs truncate">{d.model}</div>
                <div className="text-[10px] uppercase tracking-[0.18em] text-slate-500">
                  {d.family}
                </div>
              </div>
            </div>
            <div className="text-right">
              <div className="font-mono font-bold">{fmtNum(d.tokens)}</div>
              <div className="font-mono text-[10px] text-slate-500">{fmtUSD(d.cost_usd)}</div>
            </div>
          </div>
        ))}
        {(!data || data.length === 0) && (
          <div className="text-xs text-slate-500 font-mono">No usage in this window.</div>
        )}
      </div>
    </div>
  );
}
