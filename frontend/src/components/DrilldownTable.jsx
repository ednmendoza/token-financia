import { fmtNum, fmtUSD } from "@/lib/format";
import { DASHBOARD } from "@/constants/testIds";
import { ArrowUpRight } from "lucide-react";

const COL = {
  department: ["Department", "Users", "Tokens", "Input / Output", "Cost"],
  group: ["Group", "Users", "Tokens", "Input / Output", "Cost"],
  manager: ["Manager", "Email", "Tokens", "Events", "Cost"],
  user: ["User", "Email", "Tokens", "Events", "Cost"],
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
                <td className="px-5 py-3.5 text-right font-mono text-xs text-slate-600">
                  {(dimension === "manager" || dimension === "user") ? (
                    <>{fmtNum(r.events)}</>
                  ) : (
                    <>{fmtNum(r.input_tokens)} / {fmtNum(r.output_tokens)}</>
                  )}
                </td>
                <td className="px-5 py-3.5 text-right font-mono font-bold text-[#002FA7]">{fmtUSD(r.cost_usd)}</td>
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
