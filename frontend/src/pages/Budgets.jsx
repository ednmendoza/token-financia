import { useEffect, useState } from "react";
import {
  fetchBudgetsByScope,
  fetchBudgetRequests,
  decideBudgetRequest,
  updateBudget,
  deriveBudgets,
  cascadeBudgets,
  setOrgBudget,
  fetchAdoption,
} from "@/lib/api";
import BudgetCard from "@/components/BudgetCard";
import RequestModal from "@/components/RequestModal";
import ExportMenu from "@/components/ExportMenu";
import { fmtUSD, fmtDate, fmtNum } from "@/lib/format";
import { Check, X, Wallet, RotateCw, AlertTriangle, ArrowDownToLine, Zap, Cable, Users } from "lucide-react";
import { toast } from "sonner";

const STATUS_TABS = [
  { key: "pending", label: "Pending" },
  { key: "approved", label: "Approved" },
  { key: "rejected", label: "Rejected" },
];

const SCOPE_TABS = [
  { key: "org", label: "Org" },
  { key: "department", label: "Department" },
  { key: "group", label: "Group" },
  { key: "manager", label: "Manager" },
  { key: "user", label: "User" },
];

const STATUS_PILL = {
  pending: "border-[#f59e0b]/40 text-[#9A6800] bg-[#f59e0b]/10",
  approved: "border-[#16A34A]/40 text-[#166534] bg-[#16A34A]/10",
  rejected: "border-[#FF3B30]/40 text-[#B91C1C] bg-[#FF3B30]/10",
};

export default function Budgets() {
  const [scope, setScope] = useState("group");
  const [budgets, setBudgets] = useState([]);
  const [requests, setRequests] = useState([]);
  const [status, setStatus] = useState("pending");
  const [modalOpen, setModalOpen] = useState(false);
  const [selectedBudget, setSelectedBudget] = useState(null);
  const [threshold, setThreshold] = useState(80);
  const [showAll, setShowAll] = useState(false);
  const [deriving, setDeriving] = useState(false);
  const [cascading, setCascading] = useState(false);
  const [adoption, setAdoption] = useState(null);
  const [orgInput, setOrgInput] = useState("");

  const loadBudgets = () => fetchBudgetsByScope(scope, showAll || scope === "org" ? 0 : threshold).then(setBudgets);
  const loadRequests = () => fetchBudgetRequests(status).then(setRequests);
  const loadAdoption = () => fetchAdoption(30).then(setAdoption).catch(() => {});

  useEffect(() => { loadBudgets(); loadAdoption(); }, [scope, threshold, showAll, loadBudgets, loadAdoption]);
  useEffect(() => { loadRequests(); }, [status, loadRequests]);

  const decide = async (req, decision) => {
    try {
      await decideBudgetRequest(req.id, { decision, decided_by: "admin" });
      toast.success(decision === "approved" ? `Approved · ${req.group_name}` : `Rejected · ${req.group_name}`);
      await Promise.all([loadRequests(), loadBudgets()]);
    } catch (e) { toast.error(e?.response?.data?.detail || "Decision failed"); }
  };

  const editBudget = async (b) => {
    const v = window.prompt(`New monthly limit for ${b.scope_name} (USD)`, b.limit_usd);
    if (v === null) return;
    const num = Number(v);
    if (!Number.isFinite(num) || num <= 0) { toast.error("Invalid number"); return; }
    try { await updateBudget(b.id, num); toast.success("Budget updated"); loadBudgets(); }
    catch { toast.error("Update failed"); }
  };

  const derive = async () => {
    setDeriving(true);
    try {
      const r = await deriveBudgets();
      toast.success(`Re-derived from history · ${r.groups_refreshed} groups · ${r.users_upserted} users`);
      loadBudgets();
    } catch (e) { toast.error(e?.response?.data?.detail || "Derive failed"); }
    finally { setDeriving(false); }
  };

  const cascade = async () => {
    setCascading(true);
    try {
      const r = await cascadeBudgets();
      toast.success(`Cascaded org $${r.org_limit_usd.toLocaleString()} → $${r.per_user_share}/user`);
      loadBudgets();
    } catch (e) { toast.error(e?.response?.data?.detail || "Cascade failed (set an org budget first)"); }
    finally { setCascading(false); }
  };

  const saveOrg = async () => {
    const n = Number(orgInput);
    if (!Number.isFinite(n) || n <= 0) { toast.error("Enter a positive USD amount"); return; }
    try {
      await setOrgBudget(n);
      toast.success(`Org monthly budget set to $${n.toLocaleString()}`);
      setOrgInput("");
      loadBudgets();
    } catch (e) { toast.error(e?.response?.data?.detail || "Save failed"); }
  };

  const openRequest = (b) => { setSelectedBudget(b); setModalOpen(true); };

  const visible = budgets;
  const totalLimit = visible.reduce((s, b) => s + (b.limit_usd || 0), 0);
  const totalSpent = visible.reduce((s, b) => s + (b.spent_usd || 0), 0);
  const totalOtel = visible.reduce((s, b) => s + (b.spent_otel_usd || 0), 0);
  const totalApi = visible.reduce((s, b) => s + (b.spent_api_usd || 0), 0);
  const overCount = visible.filter((b) => b.status === "over").length;
  const warnCount = visible.filter((b) => b.status === "warning").length;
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
            Org-wide monthly cap cascades down to <span className="font-mono">department → group → manager → user</span>.
            Each level rebalances within itself — one user over, another under, the parent department stays even.
          </p>
        </div>
        <div className="flex gap-2 items-center">
          <button type="button" onClick={cascade} disabled={cascading} data-testid="cascade-budgets"
            className="border border-slate-200 px-3 py-2 text-xs uppercase tracking-[0.15em] font-bold hover:bg-slate-50 flex items-center gap-1.5 disabled:opacity-50">
            <ArrowDownToLine size={12} className={cascading ? "animate-pulse" : ""} />
            {cascading ? "Cascading…" : "Cascade top-down"}
          </button>
          <button type="button" onClick={derive} disabled={deriving} data-testid="derive-budgets"
            className="border border-slate-200 px-3 py-2 text-xs uppercase tracking-[0.15em] font-bold hover:bg-slate-50 flex items-center gap-1.5 disabled:opacity-50">
            <RotateCw size={12} className={deriving ? "animate-spin" : ""} />
            {deriving ? "Deriving…" : "Re-derive from history"}
          </button>
          <ExportMenu testid="budgets-export" />
        </div>
      </div>

      {/* Org budget setter + adoption card */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 mb-6">
        <div className="surface p-5">
          <div className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500">Org-wide monthly budget</div>
          <div className="font-heading text-xl font-bold mt-1">Top-down cap</div>
          <div className="text-xs text-slate-500 mt-1.5 mb-3">
            Set the total monthly spend the admin authorises for the org. Click <span className="font-mono text-slate-900">Cascade top-down</span> to redistribute equally per active user across every level.
          </div>
          <div className="flex items-end gap-2">
            <div className="flex-1">
              <span className="text-[10px] uppercase tracking-[0.18em] font-bold text-slate-500">New limit (USD)</span>
              <input type="number" min={0} step={500} placeholder="20000" value={orgInput}
                onChange={(e) => setOrgInput(e.target.value)} data-testid="org-budget-input"
                className="input-clean w-full mt-1.5 font-mono text-lg" />
            </div>
            <button type="button" onClick={saveOrg} data-testid="org-budget-save"
              className="bg-[#0D3D2E] text-white px-4 py-2 text-xs uppercase tracking-[0.15em] font-bold hover:bg-[#0A2E22]">
              Save
            </button>
          </div>
        </div>
        <AdoptionCard adoption={adoption} />
      </div>

      {/* Scope + threshold controls */}
      <div className="flex flex-wrap gap-3 items-center justify-between mb-6">
        <div className="flex gap-1 border border-slate-200" data-testid="scope-tabs">
          {SCOPE_TABS.map((s) => (
            <button type="button" key={s.key} onClick={() => setScope(s.key)} data-testid={`scope-${s.key}`}
              className={`px-3 py-1.5 text-xs uppercase tracking-[0.15em] font-bold transition-colors ${
                scope === s.key ? "bg-[#0F1F1A] text-white" : "bg-white text-slate-600 hover:text-slate-950"
              }`}>{s.label}</button>
          ))}
        </div>

        {scope !== "org" && (
          <div className="flex items-center gap-4 flex-wrap">
            <label className="flex items-center gap-2 text-[10px] uppercase tracking-[0.18em] font-bold text-slate-600">
              <AlertTriangle size={12} className="text-[#f59e0b]" /> Threshold
              <input type="range" min={0} max={100} step={5} value={threshold}
                onChange={(e) => { setThreshold(Number(e.target.value)); setShowAll(false); }}
                disabled={showAll} data-testid="threshold-slider"
                className="w-32 accent-[#0D3D2E] disabled:opacity-50" />
              <span className="font-mono text-slate-900 w-9 text-right">{threshold}%</span>
            </label>
            <label className="flex items-center gap-1.5 text-[10px] uppercase tracking-[0.18em] font-bold text-slate-600 cursor-pointer">
              <input type="checkbox" checked={showAll} onChange={(e) => setShowAll(e.target.checked)}
                data-testid="show-all-toggle" className="accent-[#0D3D2E]" />
              Show all
            </label>
          </div>
        )}
      </div>

      {/* Top metrics */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-4 mb-8">
        <Metric label={`${scope} budgets`} value={visible.length} sub={showAll || scope === "org" ? "all" : `≥ ${threshold}% used`} />
        <Metric label="Spent MTD (combined)" value={fmtUSD(totalSpent)} accent
          sub={<><Zap size={9} className="inline text-[#16A34A]" /> {fmtUSD(totalOtel)} OTEL · <Cable size={9} className="inline" /> {fmtUSD(totalApi)} API</>} />
        <Metric label="Over budget" value={overCount} danger={overCount > 0} sub={`${warnCount} approaching`} />
        <Metric label="Pending requests" value={pendingCount} sub="awaiting review" />
      </div>

      {/* Budget cards */}
      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4" data-testid="budget-grid">
        {visible.map((b) => (
          <BudgetCard key={b.id} budget={b} testid={`budget-card-${b.scope_id}`}
            onRequest={scope !== "org" ? () => openRequest(b) : null}
            onEdit={scope === "group" || scope === "org" ? () => editBudget(b) : null} />
        ))}
        {visible.length === 0 && (
          <div className="surface p-8 text-center text-sm text-slate-500 font-mono col-span-full">
            {scope === "org" ? "No org budget yet — set one above and click Cascade." :
             showAll ? `No ${scope} budgets configured. Click Cascade or Re-derive.` :
             `No ${scope} budgets at ≥ ${threshold}% usage. Lower the threshold or click "Show all".`}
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
              <button type="button" key={s.key} onClick={() => setStatus(s.key)} data-testid={`request-tab-${s.key}`}
                className={`px-3 py-1.5 text-xs uppercase tracking-[0.15em] font-bold transition-colors ${
                  status === s.key ? "bg-[#0D3D2E] text-white" : "bg-white text-slate-600 hover:text-slate-950"
                }`}>{s.label}</button>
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
                    <td className="px-5 py-3.5 font-mono text-xs text-slate-600 whitespace-nowrap">{fmtDate(r.created_at)}</td>
                    <td className="px-5 py-3.5"><div className="font-medium">{r.group_name}</div></td>
                    <td className="px-5 py-3.5">
                      <div className="text-xs">{r.manager_name}</div>
                      <div className="text-[10px] font-mono text-slate-500">{r.manager_email}</div>
                    </td>
                    <td className="px-5 py-3.5 text-right font-mono text-slate-600">{fmtUSD(r.current_limit)}</td>
                    <td className="px-5 py-3.5 text-right font-mono font-bold">{fmtUSD(r.requested_limit)}</td>
                    <td className="px-5 py-3.5 text-right font-mono font-bold text-[#0D3D2E]">+{fmtUSD(r.delta_usd)}</td>
                    <td className="px-5 py-3.5 text-xs text-slate-700">
                      <div>{r.reason}</div>
                      {r.justification && <div className="text-[10px] text-slate-500 mt-0.5 line-clamp-2">{r.justification}</div>}
                    </td>
                    <td className="px-5 py-3.5 text-right">
                      {r.status === "pending" ? (
                        <div className="inline-flex gap-2">
                          <button type="button" onClick={() => decide(r, "approved")} data-testid={`approve-${r.id}`}
                            className="inline-flex items-center gap-1 px-2.5 py-1 bg-[#0D3D2E] text-white text-[10px] uppercase tracking-[0.15em] font-bold hover:bg-[#0A2E22]">
                            <Check size={11} /> Approve
                          </button>
                          <button type="button" onClick={() => decide(r, "rejected")} data-testid={`reject-${r.id}`}
                            className="inline-flex items-center gap-1 px-2.5 py-1 border border-slate-200 text-[10px] uppercase tracking-[0.15em] font-bold hover:bg-slate-100">
                            <X size={11} /> Reject
                          </button>
                        </div>
                      ) : (
                        <span className={`text-[10px] font-mono font-bold uppercase tracking-[0.15em] px-2 py-0.5 border ${STATUS_PILL[r.status] || ""}`}>{r.status}</span>
                      )}
                    </td>
                  </tr>
                ))}
                {requests.length === 0 && (
                  <tr><td colSpan={8} className="px-5 py-8 text-center text-sm text-slate-500 font-mono">No {status} requests</td></tr>
                )}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <RequestModal open={modalOpen} onOpenChange={setModalOpen} budget={selectedBudget}
        onCreated={() => { loadRequests(); loadBudgets(); }} />
    </div>
  );
}

function AdoptionCard({ adoption }) {
  if (!adoption) return (
    <div className="surface p-5">
      <div className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500">Adoption inventory</div>
      <div className="font-heading text-xl font-bold mt-1">— loading —</div>
    </div>
  );
  const a = adoption;
  return (
    <div className="surface p-5" data-testid="adoption-card">
      <div className="flex items-baseline justify-between">
        <div>
          <div className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500 flex items-center gap-1.5">
            <Users size={11} /> Adoption · {a.window_days}d
          </div>
          <div className="font-heading text-xl font-bold mt-1">
            {a.any_active} / {a.total_users} active <span className="font-mono text-base text-[#0D3D2E]">({a.adoption_pct}%)</span>
          </div>
        </div>
        <div className="text-right">
          <div className="font-mono text-[10px] text-slate-500">Anthropic workspaces seen</div>
          <div className="font-mono font-bold">{a.anthropic_workspaces_seen}</div>
        </div>
      </div>
      <div className="mt-3 grid grid-cols-4 gap-2">
        <Pill label="OTEL only" value={a.otel_only} color="#16A34A" />
        <Pill label="API only" value={a.api_only} color="#94a3b8" />
        <Pill label="Both" value={a.both_channels} color="#0D3D2E" />
        <Pill label="Silent" value={a.silent} color="#FF3B30" />
      </div>
      <div className="text-[10px] font-mono text-slate-500 mt-3 italic">{a.anthropic_sync_lag_note}</div>
    </div>
  );
}

function Pill({ label, value, color }) {
  return (
    <div className="border border-slate-200 px-2 py-1.5 text-center" style={{ borderTopColor: color, borderTopWidth: 2 }}>
      <div className="text-[9px] uppercase tracking-[0.15em] font-bold text-slate-500">{label}</div>
      <div className="kpi-number text-lg mt-0.5">{fmtNum(value)}</div>
    </div>
  );
}

function Metric({ label, value, sub, accent, danger }) {
  return (
    <div className={`surface p-5 ${accent ? "bg-[#0F1F1A] text-white border-[#0F1F1A]" : ""} ${danger ? "border-l-2 border-l-[#FF3B30]" : ""}`}>
      <div className={`text-[10px] uppercase tracking-[0.2em] font-bold ${accent ? "text-slate-400" : "text-slate-500"}`}>{label}</div>
      <div className={`mt-3 kpi-number text-3xl ${danger ? "text-[#FF3B30]" : accent ? "text-white" : "text-slate-950"}`}>{value}</div>
      {sub && <div className={`mt-2 text-[11px] font-mono ${accent ? "text-slate-400" : "text-slate-500"}`}>{sub}</div>}
    </div>
  );
}
