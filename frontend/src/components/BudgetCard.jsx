import { fmtUSD } from "@/lib/format";

const STATUS_COLOR = {
  healthy: { bar: "#34C759", text: "#15803D", bg: "rgba(52,199,89,0.08)" },
  warning: { bar: "#FFCC00", text: "#9A6800", bg: "rgba(255,204,0,0.10)" },
  over: { bar: "#FF3B30", text: "#B91C1C", bg: "rgba(255,59,48,0.08)" },
};

export default function BudgetCard({ budget, onRequest, onEdit, testid }) {
  const s = STATUS_COLOR[budget.status] || STATUS_COLOR.healthy;
  const pct = Math.min(100, budget.pct_used || 0);

  return (
    <div
      data-testid={testid}
      className="surface p-5 flex flex-col gap-3 hover:border-slate-400 transition-colors"
    >
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500">
            {budget.department_name}
          </div>
          <div className="font-heading text-lg font-bold tracking-tight mt-1 truncate">
            {budget.scope_name}
          </div>
          {budget.manager_name && (
            <div className="text-[11px] font-mono text-slate-500 mt-0.5 truncate">
              {budget.manager_name}
            </div>
          )}
        </div>
        <span
          className="text-[10px] font-mono font-bold uppercase tracking-[0.15em] px-2 py-0.5"
          style={{ color: s.text, background: s.bg, border: `1px solid ${s.bar}40` }}
        >
          {budget.status}
        </span>
      </div>

      <div>
        <div className="flex items-baseline justify-between mb-2">
          <span className="kpi-number text-2xl">{fmtUSD(budget.spent_usd)}</span>
          <span className="text-[11px] font-mono text-slate-500">of {fmtUSD(budget.limit_usd)}</span>
        </div>
        <div className="h-2 bg-slate-100 relative overflow-hidden">
          <div
            className="absolute inset-y-0 left-0 transition-all duration-700"
            style={{ width: `${pct}%`, background: s.bar }}
          />
          {pct >= 80 && pct < 100 && (
            <div
              className="absolute inset-y-0 w-0.5 bg-slate-950"
              style={{ left: "80%" }}
              title="80% threshold"
            />
          )}
        </div>
        <div className="flex items-center justify-between mt-2">
          <span className="text-[11px] font-mono text-slate-500">
            {(budget.pct_used || 0).toFixed(1)}% used
          </span>
          <span className="text-[11px] font-mono text-slate-500">
            {fmtUSD(budget.remaining_usd)} left
          </span>
        </div>
      </div>

      <div className="flex gap-2 pt-1">
        <button
          type="button"
          onClick={onRequest}
          data-testid={`request-increase-${budget.scope_id}`}
          className="flex-1 bg-[#002FA7] text-white px-3 py-2 text-[10px] uppercase tracking-[0.18em] font-bold hover:bg-[#002277] transition"
        >
          Request increase
        </button>
        {onEdit && (
          <button
            type="button"
            onClick={onEdit}
            data-testid={`edit-budget-${budget.scope_id}`}
            className="border border-slate-200 px-3 py-2 text-[10px] uppercase tracking-[0.18em] font-bold hover:bg-slate-50 transition"
          >
            Edit
          </button>
        )}
      </div>
    </div>
  );
}
