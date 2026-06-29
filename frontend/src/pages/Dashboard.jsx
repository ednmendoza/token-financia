import { useEffect, useState } from "react";
import {
  fetchSummary,
  fetchTimeseries,
  fetchModelMix,
  fetchBreakdown,
  fetchBudgets,
} from "@/lib/api";
import KpiCard from "@/components/KpiCard";
import UsageTimeSeries from "@/components/UsageTimeSeries";
import ModelBreakdown from "@/components/ModelBreakdown";
import DrilldownTable from "@/components/DrilldownTable";
import RealtimeStrip from "@/components/RealtimeStrip";
import SourceMixCard from "@/components/SourceMixCard";
import ExportMenu from "@/components/ExportMenu";
import { fmtNum, fmtUSD } from "@/lib/format";
import { DASHBOARD, KPI } from "@/constants/testIds";
import { Link } from "react-router-dom";
import { ArrowUpRight, AlertTriangle } from "lucide-react";

const DIMENSIONS = [
  { key: "department", label: "Department" },
  { key: "group", label: "Group" },
  { key: "manager", label: "Manager" },
  { key: "user", label: "Individual" },
];

const RANGES = [
  { key: 1, label: "Today" },
  { key: 7, label: "7 days" },
  { key: 14, label: "14 days" },
  { key: 30, label: "30 days" },
];

export default function Dashboard() {
  const [range, setRange] = useState(7);
  const [dimension, setDimension] = useState("department");
  const [summary, setSummary] = useState(null);
  const [series, setSeries] = useState([]);
  const [models, setModels] = useState([]);
  const [breakdown, setBreakdown] = useState([]);
  const [budgets, setBudgets] = useState([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let mounted = true;
    setLoading(true);
    Promise.all([
      fetchSummary(range),
      fetchTimeseries(14),
      fetchModelMix(range),
    ])
      .then(([s, t, m]) => {
        if (!mounted) return;
        setSummary(s);
        setSeries(t);
        setModels(m);
      })
      .finally(() => mounted && setLoading(false));
    return () => {
      mounted = false;
    };
  }, [range]);

  useEffect(() => {
    fetchBreakdown(dimension, range).then(setBreakdown);
  }, [dimension, range]);

  useEffect(() => {
    fetchBudgets().then(setBudgets);
    const t = setInterval(() => fetchBudgets().then(setBudgets).catch(() => {}), 30000);
    return () => clearInterval(t);
  }, []);

  return (
    <div className="px-8 py-8 md:px-10 lg:px-12 max-w-[1600px]">
      {/* Header */}
      <div className="flex items-end justify-between border-b border-slate-200 pb-6 mb-8">
        <div>
          <div className="text-[10px] uppercase tracking-[0.25em] font-bold text-slate-500">Overview</div>
          <h1 className="font-heading text-4xl md:text-5xl font-black tracking-tighter mt-2 text-slate-950">
            AI Token utilization
          </h1>
          <p className="text-sm text-slate-600 mt-2 max-w-xl">
            Daily Claude / Anthropic consumption rolled up across departments, groups, managers, and individual users.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <ExportMenu testid="dashboard-export" />
          <div className="flex gap-1 border border-slate-200" data-testid={DASHBOARD.rangeSelect}>
            {RANGES.map((r) => (
              <button
                type="button"
                key={r.key}
                onClick={() => setRange(r.key)}
                data-testid={`range-${r.key}`}
                className={`px-4 py-2 text-xs uppercase tracking-[0.15em] font-bold transition-colors ${
                  range === r.key
                    ? "bg-[#0F1F1A] text-white"
                    : "bg-white text-slate-600 hover:text-slate-950"
                }`}
              >
                {r.label}
              </button>
            ))}
          </div>
        </div>
      </div>

      {/* Realtime OTEL strip */}
      <RealtimeStrip />

      {/* KPIs */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
        <KpiCard
          testid={KPI.totalTokens}
          label="Total tokens"
          value={loading ? "—" : fmtNum(summary?.total_tokens || 0)}
          sub={`${fmtNum(summary?.input_tokens || 0)} in · ${fmtNum(summary?.output_tokens || 0)} out`}
        />
        <KpiCard
          testid={KPI.totalCost}
          label="Total cost"
          value={loading ? "—" : fmtUSD(summary?.cost_usd || 0)}
          sub={`${summary?.events || 0} events`}
          accent
        />
        <KpiCard
          testid={KPI.activeUsers}
          label="Active users"
          value={loading ? "—" : fmtNum(summary?.active_users || 0)}
          sub={`window · ${range}d`}
        />
        <KpiCard
          testid={KPI.topModel}
          label="Top model"
          value={summary?.top_model_family || "—"}
          sub={summary?.top_model || "no data"}
        />
      </div>

      {/* Chart row */}
      <div className="mt-6 grid grid-cols-1 lg:grid-cols-3 gap-4">
        <div className="lg:col-span-2">
          <UsageTimeSeries data={series} />
        </div>
        <div className="grid grid-cols-1 gap-4">
          <ModelBreakdown data={models} />
          <SourceMixCard days={range} />
        </div>
      </div>

      {/* Budgets snapshot */}
      <div className="mt-8">
        <div className="flex items-center justify-between mb-4">
          <div>
            <div className="text-[10px] uppercase tracking-[0.25em] font-bold text-slate-500">Budgets</div>
            <h2 className="font-heading text-2xl font-bold tracking-tight mt-1">Monthly budget pulse</h2>
          </div>
          <Link
            to="/budgets"
            data-testid="dashboard-go-to-budgets"
            className="border border-slate-200 px-3 py-2 text-xs uppercase tracking-[0.15em] font-bold hover:bg-slate-50 transition flex items-center gap-1.5"
          >
            Manage budgets <ArrowUpRight size={12} />
          </Link>
        </div>
        <div
          className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3"
          data-testid="dashboard-budget-grid"
        >
          {budgets.slice(0, 6).map((b) => (
            <BudgetPulse key={b.id} budget={b} />
          ))}
          {budgets.length === 0 && (
            <div className="text-xs font-mono text-slate-500 col-span-full">No budgets configured</div>
          )}
        </div>
      </div>

      {/* Drill-down */}
      <div className="mt-8">
        <div className="flex items-center justify-between mb-4">
          <div>
            <div className="text-[10px] uppercase tracking-[0.25em] font-bold text-slate-500">Hierarchy</div>
            <h2 className="font-heading text-2xl font-bold tracking-tight mt-1">Drill-down</h2>
          </div>
          <div className="flex gap-1 border border-slate-200" data-testid={DASHBOARD.dimensionTabs}>
            {DIMENSIONS.map((d) => (
              <button
                type="button"
                key={d.key}
                onClick={() => setDimension(d.key)}
                data-testid={`dimension-${d.key}`}
                className={`px-4 py-2 text-xs uppercase tracking-[0.15em] font-bold transition-colors ${
                  dimension === d.key
                    ? "bg-[#0D3D2E] text-white"
                    : "bg-white text-slate-600 hover:text-slate-950"
                }`}
              >
                {d.label}
              </button>
            ))}
          </div>
        </div>
        <DrilldownTable dimension={dimension} rows={breakdown} />
      </div>
    </div>
  );
}

function BudgetPulse({ budget }) {
  const colors = {
    healthy: "#34C759",
    warning: "#FFCC00",
    over: "#FF3B30",
  };
  const c = colors[budget.status] || colors.healthy;
  const pct = Math.min(100, budget.pct_used || 0);
  return (
    <Link
      to="/budgets"
      data-testid={`dashboard-budget-${budget.scope_id}`}
      className="surface p-4 hover:border-slate-400 transition-colors flex flex-col gap-2"
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="text-[10px] uppercase tracking-[0.18em] font-bold text-slate-500 truncate">
            {budget.department_name}
          </div>
          <div className="font-heading text-base font-bold tracking-tight mt-0.5 truncate">{budget.scope_name}</div>
        </div>
        {budget.status !== "healthy" && (
          <AlertTriangle size={13} style={{ color: c }} />
        )}
      </div>
      <div className="flex items-baseline justify-between text-xs">
        <span className="kpi-number text-lg">{fmtUSD(budget.spent_usd)}</span>
        <span className="font-mono text-slate-500">/ {fmtUSD(budget.limit_usd)}</span>
      </div>
      <div className="h-1.5 bg-slate-100 overflow-hidden">
        <div className="h-full transition-all duration-500" style={{ width: `${pct}%`, background: c }} />
      </div>
      <div className="text-[10px] font-mono text-slate-500 flex justify-between">
        <span>{pct.toFixed(0)}% used</span>
        <span>{fmtUSD(budget.remaining_usd)} left</span>
      </div>
    </Link>
  );
}
