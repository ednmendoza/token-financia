import { useEffect, useState } from "react";
import {
  fetchBudgets,
  fetchBudgetRequests,
  decideBudgetRequest,
  updateBudget,
} from "@/lib/api";
import BudgetCard from "@/components/BudgetCard";
import RequestModal from "@/components/RequestModal";
import ExportMenu from "@/components/ExportMenu";
import { fmtUSD, fmtDate } from "@/lib/format";
import { Check, X, Wallet } from "lucide-react";
import { toast } from "sonner";

const STATUS_TABS = [
  { key: "pending", label: "Pending" },
  { key: "approved", label: "Approved" },
  { key: "rejected", label: "Rejected" },
];

const STATUS_PILL = {
  pending: "border-[#FFCC00]/40 text-[#9A6800] bg-[#FFCC00]/10",
  approved: "border-[#34C759]/40 text-[#166534] bg-[#34C759]/10",
  rejected: "border-[#FF3B30]/40 text-[#B91C1C] bg-[#FF3B30]/10",
};

export default function Budgets() {
  const [budgets, setBudgets] = useState([]);
  const [requests, setRequests] = useState([]);
  const [status, setStatus] = useState("pending");
  const [modalOpen, setModalOpen] = useState(false);
  const [selectedBudget, setSelectedBudget] = useState(null);
  const [filterDept, setFilterDept] = useState("ALL");

  const loadBudgets = () => fetchBudgets().then(setBudgets);
  const loadRequests = () => fetchBudgetRequests(status).then(setRequests);

  useEffect(() => {
    loadBudgets();
  }, []);

  useEffect(() => {
    loadRequests();
  }, [status]);

  const decide = async (req, decision) => {
    try {
      await decideBudgetRequest(req.id, { decision, decided_by: "admin" });
      toast.success(
        decision === "approved"
          ? `Approved · ${req.group_name} now ${fmtUSD(req.requested_limit)}`
          : `Rejected · ${req.group_name}`
      );
      await Promise.all([loadRequests(), loadBudgets()]);
    } catch (e) {
      toast.error(e?.response?.data?.detail || "Decision failed");
    }
  };

  const editBudget = async (b) => {
    const v = window.prompt(`New monthly limit for ${b.scope_name} (USD)`, b.limit_usd);
    if (v === null) return;
    const num = Number(v);
    if (!Number.isFinite(num) || num <= 0) {
      toast.error("Invalid number");
      return;
    }
    try {
      await updateBudget(b.id, num);
      toast.success("Budget updated");
      loadBudgets();
    } catch {
      toast.error("Update failed");
    }
  };

  const openRequest = (b) => {
    setSelectedBudget(b);
    setModalOpen(true);
  };

  const departments = Array.from(new Set(budgets.map((b) => b.department_name).filter(Boolean)));
  const visible =
    filterDept === "ALL"
      ? budgets
      : budgets.filter((b) => b.department_name === filterDept);

  const totalLimit = budgets.reduce((s, b) => s + (b.limit_usd || 0), 0);
  const totalSpent = budgets.reduce((s, b) => s + (b.spent_usd || 0), 0);
  const overCount = budgets.filter((b) => b.status === "over").length;
  const warnCount = budgets.filter((b) => b.status === "warning").length;
  const pendingCount = requests.filter((r) => r.status === "pending").length;

  return (
    <div className="px-8 py-8 md:px-10 lg:px-12 max-w-[1600px]">
      <div className="border-b border-slate-200 pb-6 mb-8 flex items-end justify-between gap-4">
        <div>
          <div className="text-[10px] uppercase tracking-[0.25em] font-bold text-slate-500 flex items-center gap-2">
            <Wallet size={12} /> Budgets
          </div>
          <h1 className="font-heading text-4xl md:text-5xl font-black tracking-tighter mt-2">
            Budgets &amp; requests
          </h1>
          <p className="text-sm text-slate-600 mt-2 max-w-2xl">
            Monthly USD ceilings per group, with month-to-date utilisation. Managers can submit
            increase requests; admins approve or reject them inline.
          </p>
        </div>
        <ExportMenu testid="budgets-export" />
      </div>

      {/* Top metrics */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-4 mb-8">
        <Metric label="Total monthly limit" value={fmtUSD(totalLimit)} />
        <Metric label="Spent month-to-date" value={fmtUSD(totalSpent)} accent />
        <Metric
          label="Over budget"
          value={overCount}
          danger={overCount > 0}
          sub={`${warnCount} approaching`}
        />
        <Metric label="Pending requests" value={pendingCount} sub="awaiting review" />
      </div>

      {/* Filter pills */}
      <div className="flex items-center justify-between mb-4 flex-wrap gap-3">
        <div className="flex gap-1 border border-slate-200" data-testid="budget-dept-filter">
          <button
            type="button"
            onClick={() => setFilterDept("ALL")}
            className={`px-3 py-1.5 text-xs uppercase tracking-[0.15em] font-bold transition-colors ${
              filterDept === "ALL" ? "bg-[#05050A] text-white" : "bg-white text-slate-600 hover:text-slate-950"
            }`}
          >
            All
          </button>
          {departments.map((d) => (
            <button
              type="button"
              key={d}
              onClick={() => setFilterDept(d)}
              className={`px-3 py-1.5 text-xs uppercase tracking-[0.15em] font-bold transition-colors ${
                filterDept === d ? "bg-[#05050A] text-white" : "bg-white text-slate-600 hover:text-slate-950"
              }`}
            >
              {d}
            </button>
          ))}
        </div>
        <div className="text-[10px] uppercase tracking-[0.2em] text-slate-500 font-mono">
          {visible.length} group budgets
        </div>
      </div>

      {/* Budget cards */}
      <div
        className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4"
        data-testid="budget-grid"
      >
        {visible.map((b) => (
          <BudgetCard
            key={b.id}
            budget={b}
            testid={`budget-card-${b.scope_id}`}
            onRequest={() => openRequest(b)}
            onEdit={() => editBudget(b)}
          />
        ))}
        {visible.length === 0 && (
          <div className="surface p-8 text-center text-sm text-slate-500 font-mono col-span-full">
            No budgets in this view
          </div>
        )}
      </div>

      {/* Requests */}
      <div className="mt-12">
        <div className="flex items-center justify-between mb-4">
          <div>
            <div className="text-[10px] uppercase tracking-[0.25em] font-bold text-slate-500">Workflow</div>
            <h2 className="font-heading text-2xl font-bold tracking-tight mt-1">Increase requests</h2>
          </div>
          <div className="flex gap-1 border border-slate-200" data-testid="request-status-tabs">
            {STATUS_TABS.map((s) => (
              <button
                type="button"
                key={s.key}
                onClick={() => setStatus(s.key)}
                data-testid={`request-tab-${s.key}`}
                className={`px-3 py-1.5 text-xs uppercase tracking-[0.15em] font-bold transition-colors ${
                  status === s.key ? "bg-[#002FA7] text-white" : "bg-white text-slate-600 hover:text-slate-950"
                }`}
              >
                {s.label}
              </button>
            ))}
          </div>
        </div>

        <div className="surface">
          <div className="table-wrap overflow-x-auto">
            <table className="w-full text-sm" data-testid="requests-table">
              <thead>
                <tr className="border-b-2 border-slate-900">
                  <th className="px-5 py-3 text-[10px] uppercase tracking-[0.18em] font-bold text-left">Submitted</th>
                  <th className="px-5 py-3 text-[10px] uppercase tracking-[0.18em] font-bold text-left">Group</th>
                  <th className="px-5 py-3 text-[10px] uppercase tracking-[0.18em] font-bold text-left">Manager</th>
                  <th className="px-5 py-3 text-[10px] uppercase tracking-[0.18em] font-bold text-right">Current</th>
                  <th className="px-5 py-3 text-[10px] uppercase tracking-[0.18em] font-bold text-right">Requested</th>
                  <th className="px-5 py-3 text-[10px] uppercase tracking-[0.18em] font-bold text-right">Δ</th>
                  <th className="px-5 py-3 text-[10px] uppercase tracking-[0.18em] font-bold text-left">Reason</th>
                  <th className="px-5 py-3 text-[10px] uppercase tracking-[0.18em] font-bold text-right">Status</th>
                </tr>
              </thead>
              <tbody>
                {requests.map((r) => (
                  <tr key={r.id} className="border-b border-slate-200 hover:bg-slate-50 transition-colors">
                    <td className="px-5 py-3.5 font-mono text-xs text-slate-600 whitespace-nowrap">
                      {fmtDate(r.created_at)}
                    </td>
                    <td className="px-5 py-3.5">
                      <div className="font-medium">{r.group_name}</div>
                    </td>
                    <td className="px-5 py-3.5">
                      <div className="text-xs">{r.manager_name}</div>
                      <div className="text-[10px] font-mono text-slate-500">{r.manager_email}</div>
                    </td>
                    <td className="px-5 py-3.5 text-right font-mono text-slate-600">{fmtUSD(r.current_limit)}</td>
                    <td className="px-5 py-3.5 text-right font-mono font-bold">{fmtUSD(r.requested_limit)}</td>
                    <td className="px-5 py-3.5 text-right font-mono font-bold text-[#002FA7]">+{fmtUSD(r.delta_usd)}</td>
                    <td className="px-5 py-3.5 text-xs text-slate-700">
                      <div>{r.reason}</div>
                      {r.justification && (
                        <div className="text-[10px] text-slate-500 mt-0.5 line-clamp-2">{r.justification}</div>
                      )}
                    </td>
                    <td className="px-5 py-3.5 text-right">
                      {r.status === "pending" ? (
                        <div className="inline-flex gap-2">
                          <button
                            type="button"
                            onClick={() => decide(r, "approved")}
                            data-testid={`approve-${r.id}`}
                            className="inline-flex items-center gap-1 px-2.5 py-1 bg-[#002FA7] text-white text-[10px] uppercase tracking-[0.15em] font-bold hover:bg-[#002277]"
                          >
                            <Check size={11} /> Approve
                          </button>
                          <button
                            type="button"
                            onClick={() => decide(r, "rejected")}
                            data-testid={`reject-${r.id}`}
                            className="inline-flex items-center gap-1 px-2.5 py-1 border border-slate-200 text-[10px] uppercase tracking-[0.15em] font-bold hover:bg-slate-100"
                          >
                            <X size={11} /> Reject
                          </button>
                        </div>
                      ) : (
                        <span
                          className={`text-[10px] font-mono font-bold uppercase tracking-[0.15em] px-2 py-0.5 border ${STATUS_PILL[r.status] || ""}`}
                        >
                          {r.status}
                        </span>
                      )}
                    </td>
                  </tr>
                ))}
                {requests.length === 0 && (
                  <tr>
                    <td colSpan={8} className="px-5 py-8 text-center text-sm text-slate-500 font-mono">
                      No {status} requests
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <RequestModal
        open={modalOpen}
        onOpenChange={setModalOpen}
        budget={selectedBudget}
        onCreated={() => {
          loadRequests();
          loadBudgets();
        }}
      />
    </div>
  );
}

function Metric({ label, value, sub, accent, danger }) {
  return (
    <div
      className={`surface p-5 ${accent ? "bg-[#05050A] text-white border-[#05050A]" : ""} ${
        danger ? "border-l-2 border-l-[#FF3B30]" : ""
      }`}
    >
      <div className={`text-[10px] uppercase tracking-[0.2em] font-bold ${accent ? "text-slate-400" : "text-slate-500"}`}>
        {label}
      </div>
      <div className={`mt-3 kpi-number text-3xl ${danger ? "text-[#FF3B30]" : accent ? "text-white" : "text-slate-950"}`}>{value}</div>
      {sub && (
        <div className={`mt-2 text-[11px] font-mono ${accent ? "text-slate-400" : "text-slate-500"}`}>{sub}</div>
      )}
    </div>
  );
}
