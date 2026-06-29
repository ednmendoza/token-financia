import { fmtNum, fmtUSD } from "@/lib/format";
import { DASHBOARD } from "@/constants/testIds";
import { ArrowUpRight } from "lucide-react";

function SourceSplit({ api, otel }) {
  const total = (api || 0) + (otel || 0);
  if (total === 0) return <span className="font-mono text-xs text-slate-400">—</span>;
  const apiPct = (api / total) * 100;
  const otelPct = (otel / total) * 100;
  return (
    <div className="inline-flex flex-col items-end gap-1">
      <div className="flex h-1.5 w-24 overflow-hidden border border-slate-200">
        <div style={{ width: `${apiPct}%`, background: "#94a3b8" }} title={`API ${fmtNum(api)}`} />
        <div style={{ width: `${otelPct}%`, background: "#0D3D2E" }} title={`OTEL ${fmtNum(otel)}`} />
      </div>
      <div className="font-mono text-[10px] text-slate-600 leading-none">
        <span className="text-slate-500">{fmtNum(api)}</span>
        <span className="text-slate-300 mx-1">/</span>
        <span className="text-[#0D3D2E] font-bold">{fmtNum(otel)}</span>
      </div>
    </div>
  );
}

const COL = {
  department: ["Department", "Users", "Tokens", "API / OTEL", "Cost"],
  group: ["Group", "Users", "Tokens", "API / OTEL", "Cost"],
  manager: ["Manager", "Email", "Tokens", "API / OTEL", "Cost"],
  user: ["User", "Email", "Tokens", "API / OTEL", "Cost"],
};

export default function DrilldownTable({ dimension, rows }) {
  const cols = COL[dimension] || COL.department;
  const sorted = [...(rows || [])].sort((a, b) => b.tokens - a.tokens);

  return (
    <div className="surface">
      <div className="px-5 py-4 border-b border-slate-200 flex items-center justify-between">
        <div>
          <div className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500">Drill-down</div>
          <div className="font-heading text-xl font-bold mt-1 capitalize">By {dimension}</div>
        </div>
        <div className="text-[10px] uppercase tracking-[0.2em] text-slate-500 font-mono">
          {sorted.length} rows • last 7d
        </div>
      </div>

      <div className="table-wrap overflow-x-auto">
        <table data-testid={DASHBOARD.drilldownTable} className="w-full text-sm">
          <thead>
            <tr className="border-b-2 border-slate-900">
              {cols.map((c, i) => (
                <th
                  key={c}
                  className={`px-5 py-3 text-[10px] uppercase tracking-[0.18em] font-bold text-slate-950 ${i >= 2 ? "text-right" : "text-left"}`}
                >
                  {c}
                </th>
              ))}
              <th className="w-8" />
            </tr>
          </thead>
          <tbody>
            {sorted.map((r, idx) => (
              <tr
                key={r.id || idx}
                data-testid={DASHBOARD.drilldownRow}
                className="border-b border-slate-200 hover:bg-slate-50 transition-colors"
              >
                <td className="px-5 py-3.5">
                  <div className="font-mono font-medium text-slate-950">{r.name}</div>
                </td>
                {(dimension === "department" || dimension === "group") && (
                  <td className="px-5 py-3.5 font-mono text-slate-700">{r.user_count}</td>
                )}
                {(dimension === "manager" || dimension === "user") && (
                  <td className="px-5 py-3.5 font-mono text-xs text-slate-500">{r.email || "—"}</td>
                )}
                <td className="px-5 py-3.5 text-right font-mono font-bold">{fmtNum(r.tokens)}</td>
                <td className="px-5 py-3.5 text-right">
                  <SourceSplit api={r.api_tokens || 0} otel={r.otel_tokens || 0} />
                </td>
                <td className="px-5 py-3.5 text-right font-mono font-bold text-[#0D3D2E]">{fmtUSD(r.cost_usd)}</td>
                <td className="pr-5">
                  <ArrowUpRight size={14} className="text-slate-400" strokeWidth={1.5} />
                </td>
              </tr>
            ))}
            {sorted.length === 0 && (
              <tr>
                <td colSpan={cols.length + 1} className="px-5 py-8 text-center text-sm text-slate-500 font-mono">
                  No data in this window
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
