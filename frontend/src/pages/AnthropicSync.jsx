import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  fetchAnthropicKeyStatus,
  saveAnthropicKey,
  testAnthropicKey,
  clearAnthropicKey,
  runAnthropicSync,
  fetchAnthropicSyncs,
  fetchAnthropicSummary,
} from "@/lib/api";
import { fmtNum, fmtUSD, fmtDate } from "@/lib/format";
import { toast } from "sonner";
import {
  KeyRound,
  CheckCircle2,
  XCircle,
  RotateCw,
  Plug,
  CloudDownload,
  Calendar as CalIcon,
  Building2,
} from "lucide-react";

export default function AnthropicSync() {
  const navigate = useNavigate();
  const [status, setStatus] = useState(null);
  const [keyInput, setKeyInput] = useState("");
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);

  const today = new Date().toISOString().slice(0, 10);
  const sevenAgo = new Date(Date.now() - 7 * 86400000).toISOString().slice(0, 10);
  const [start, setStart] = useState(sevenAgo);
  const [end, setEnd] = useState(today);
  const [syncing, setSyncing] = useState(false);

  const [syncs, setSyncs] = useState([]);
  const [summary, setSummary] = useState(null);

  const loadStatus = () => fetchAnthropicKeyStatus().then(setStatus);
  const loadHistory = () => fetchAnthropicSyncs(15).then(setSyncs);
  const loadSummary = () => fetchAnthropicSummary(30).then(setSummary).catch(() => {});

  useEffect(() => {
    loadStatus();
    loadHistory();
    loadSummary();
  }, []);

  const configured = !!status?.configured;

  const handleSave = async (e) => {
    e.preventDefault();
    if (!keyInput.startsWith("sk-ant-admin")) {
      toast.error("Key must start with 'sk-ant-admin'");
      return;
    }
    setSaving(true);
    try {
      const res = await saveAnthropicKey(keyInput.trim());
      toast.success(`Key validated · org ${res.organization?.name || res.organization?.id || "loaded"}`);
      setKeyInput("");
      loadStatus();
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Failed to save key");
    } finally {
      setSaving(false);
    }
  };

  const handleTest = async () => {
    setTesting(true);
    try {
      const r = await testAnthropicKey();
      toast.success(`Connected · org ${r.organization?.name || r.organization?.id || ""}`);
      loadStatus();
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Test failed");
    } finally {
      setTesting(false);
    }
  };

  const handleClear = async () => {
    if (!window.confirm("Disconnect the Anthropic Admin key from this dashboard?")) return;
    await clearAnthropicKey();
    toast.success("Key removed");
    loadStatus();
  };

  const handleSync = async (e) => {
    e.preventDefault();
    if (!configured) {
      toast.error("Save an Admin key first");
      return;
    }
    setSyncing(true);
    try {
      const r = await runAnthropicSync(start, end);
      toast.success(`Synced · ${fmtNum(r.total_tokens)} tokens · ${fmtUSD(r.total_cost_usd)}`);
      loadHistory();
      loadSummary();
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Sync failed");
    } finally {
      setSyncing(false);
    }
  };

  const orgName = useMemo(() => {
    const org = status?.organization;
    if (!org) return null;
    return org.name || org.organization_name || org.id || null;
  }, [status]);

  return (
    <div className="px-8 py-8 md:px-10 lg:px-12 max-w-[1600px]">
      <div className="border-b border-slate-200 pb-6 mb-8">
        <div className="text-[10px] uppercase tracking-[0.25em] font-bold text-slate-500 flex items-center gap-2">
          <Plug size={12} /> Enterprise integration
        </div>
        <h1 className="font-heading text-4xl md:text-5xl font-black tracking-tighter mt-2">
          Anthropic Admin sync
        </h1>
        <p className="text-sm text-slate-600 mt-2 max-w-2xl">
          Pull organisation-wide Claude usage &amp; cost directly from Anthropic&apos;s Admin API.
          Manual or scheduled daily (02:00&nbsp;UTC) sync. Key is stored on the backend and never
          leaves the server.
        </p>
      </div>

      {/* Status + connection */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4 mb-8">
        <div className="lg:col-span-2 surface p-6">
          <div className="flex items-center justify-between mb-4">
            <div>
              <div className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500">Connection</div>
              <div className="font-heading text-xl font-bold mt-1 flex items-center gap-2">
                {configured ? (
                  <>
                    <CheckCircle2 size={18} className="text-[#34C759]" /> Connected
                  </>
                ) : (
                  <>
                    <XCircle size={18} className="text-slate-400" /> Not configured
                  </>
                )}
              </div>
            </div>
            {configured && (
              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={handleTest}
                  disabled={testing}
                  data-testid="anthropic-test-key"
                  className="border border-slate-200 px-3 py-1.5 text-[10px] uppercase tracking-[0.15em] font-bold hover:bg-slate-50 flex items-center gap-1.5 disabled:opacity-50"
                >
                  <RotateCw size={11} className={testing ? "animate-spin" : ""} /> Test
                </button>
                <button
                  type="button"
                  onClick={handleClear}
                  data-testid="anthropic-clear-key"
                  className="border border-[#FF3B30]/30 text-[#B91C1C] px-3 py-1.5 text-[10px] uppercase tracking-[0.15em] font-bold hover:bg-[#FF3B30]/5"
                >
                  Disconnect
                </button>
              </div>
            )}
          </div>

          {configured ? (
            <div className="grid grid-cols-2 gap-4">
              <Field label="Organisation" value={orgName ? <span className="flex items-center gap-1.5"><Building2 size={12} /> {orgName}</span> : <span className="text-slate-400">—</span>} />
              <Field label="Admin key" value={<span className="font-mono">{status.masked}</span>} />
              <Field label="Saved at" value={<span className="font-mono text-xs">{fmtDate(status.saved_at)}</span>} />
              <Field label="Last validated" value={<span className="font-mono text-xs">{fmtDate(status.last_validated_at)}</span>} />
            </div>
          ) : (
            <form onSubmit={handleSave} className="space-y-3">
              <label className="block">
                <span className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500">
                  Anthropic Admin API key
                </span>
                <input
                  type="password"
                  autoComplete="off"
                  value={keyInput}
                  onChange={(e) => setKeyInput(e.target.value)}
                  placeholder="sk-ant-admin-..."
                  data-testid="anthropic-key-input"
                  className="input-clean w-full mt-1.5 font-mono"
                />
                <div className="text-[11px] text-slate-500 mt-1.5">
                  Generate one in <span className="font-mono">Claude Console → Admin keys</span>. We&apos;ll validate it via <span className="font-mono">/v1/organizations/me</span> before saving.
                </div>
              </label>
              <button
                type="submit"
                disabled={saving || !keyInput}
                data-testid="anthropic-save-key"
                className="bg-[#002FA7] text-white px-4 py-2 text-xs uppercase tracking-[0.15em] font-bold hover:bg-[#002277] flex items-center gap-2 disabled:opacity-50"
              >
                <KeyRound size={12} /> {saving ? "Validating…" : "Save & validate"}
              </button>
            </form>
          )}
        </div>

        <div className="surface p-6">
          <div className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500">Schedule</div>
          <div className="font-heading text-xl font-bold mt-1">Daily auto-sync</div>
          <div className="text-sm text-slate-600 mt-3">
            A background job pulls the previous day&apos;s usage &amp; cost every day at{" "}
            <span className="font-mono text-slate-900">02:00 UTC</span>. Manual range pulls are
            below.
          </div>
          <div className="mt-4 text-[11px] font-mono text-slate-500">
            Next run: <span className="text-slate-900">{nextRun()}</span>
          </div>
        </div>
      </div>

      {/* Manual sync */}
      <div className="surface p-6 mb-8">
        <div className="flex items-end justify-between flex-wrap gap-4">
          <div>
            <div className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500 flex items-center gap-2">
              <CloudDownload size={12} /> Manual sync
            </div>
            <div className="font-heading text-xl font-bold mt-1">Pull a custom date range</div>
            <div className="text-xs text-slate-600 mt-1 max-w-lg">
              Daily buckets, grouped by workspace × model. Reruns are idempotent — overlapping ranges upsert in place.
            </div>
          </div>
          <form onSubmit={handleSync} className="flex flex-wrap items-end gap-3">
            <label className="block">
              <span className="text-[10px] uppercase tracking-[0.18em] font-bold text-slate-500 flex items-center gap-1">
                <CalIcon size={11} /> Start
              </span>
              <input
                type="date"
                value={start}
                onChange={(e) => setStart(e.target.value)}
                data-testid="anthropic-start"
                className="input-clean mt-1 font-mono"
              />
            </label>
            <label className="block">
              <span className="text-[10px] uppercase tracking-[0.18em] font-bold text-slate-500 flex items-center gap-1">
                <CalIcon size={11} /> End
              </span>
              <input
                type="date"
                value={end}
                onChange={(e) => setEnd(e.target.value)}
                data-testid="anthropic-end"
                className="input-clean mt-1 font-mono"
              />
            </label>
            <button
              type="submit"
              disabled={syncing || !configured}
              data-testid="anthropic-sync-run"
              className="bg-[#05050A] text-white px-4 py-2 text-xs uppercase tracking-[0.15em] font-bold hover:bg-black disabled:opacity-50 flex items-center gap-2"
            >
              <CloudDownload size={12} className={syncing ? "animate-bounce" : ""} />
              {syncing ? "Syncing…" : "Sync now"}
            </button>
          </form>
        </div>
      </div>

      {/* Summary */}
      <div className="mb-6">
        <div className="text-[10px] uppercase tracking-[0.25em] font-bold text-slate-500">Snapshot · last 30d</div>
        <h2 className="font-heading text-2xl font-bold tracking-tight mt-1 mb-4">Pulled data</h2>
        <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
          <Metric label="Tokens pulled" value={fmtNum(summary?.total_tokens || 0)} />
          <Metric label="Cost (USD)" value={fmtUSD(summary?.total_cost_usd || 0)} accent />
          <Metric label="Workspaces" value={fmtNum((summary?.workspaces || []).length)} />
          <Metric
            label="Models seen"
            value={fmtNum((summary?.models || []).length)}
            sub={summary?.last_sync ? `last sync ${fmtDate(summary.last_sync.started_at)}` : "no syncs yet"}
          />
        </div>
      </div>

      {/* Sync history */}
      <div className="surface">
        <div className="px-5 py-4 border-b border-slate-200">
          <div className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500">Sync history</div>
          <div className="font-heading text-xl font-bold mt-1">Recent pulls</div>
        </div>
        <div className="table-wrap overflow-x-auto">
          <table className="w-full text-sm" data-testid="anthropic-syncs-table">
            <thead>
              <tr className="border-b-2 border-slate-900">
                <th className="px-5 py-3 text-[10px] uppercase tracking-[0.18em] font-bold text-left">Started</th>
                <th className="px-5 py-3 text-[10px] uppercase tracking-[0.18em] font-bold text-left">Source</th>
                <th className="px-5 py-3 text-[10px] uppercase tracking-[0.18em] font-bold text-left">Range</th>
                <th className="px-5 py-3 text-[10px] uppercase tracking-[0.18em] font-bold text-right">Usage rows</th>
                <th className="px-5 py-3 text-[10px] uppercase tracking-[0.18em] font-bold text-right">Cost rows</th>
                <th className="px-5 py-3 text-[10px] uppercase tracking-[0.18em] font-bold text-right">Tokens</th>
                <th className="px-5 py-3 text-[10px] uppercase tracking-[0.18em] font-bold text-right">Cost</th>
                <th className="px-5 py-3 text-[10px] uppercase tracking-[0.18em] font-bold text-right">Status</th>
              </tr>
            </thead>
            <tbody>
              {syncs.map((s) => (
                <tr key={s.id} className="border-b border-slate-200 hover:bg-slate-50">
                  <td className="px-5 py-3 font-mono text-xs text-slate-600 whitespace-nowrap">{fmtDate(s.started_at)}</td>
                  <td className="px-5 py-3">
                    <span className="text-[10px] font-mono font-bold uppercase tracking-[0.15em] px-2 py-0.5 border border-slate-300 bg-slate-50">
                      {s.source}
                    </span>
                  </td>
                  <td className="px-5 py-3 font-mono text-xs">{s.start_date} → {s.end_date}</td>
                  <td className="px-5 py-3 text-right font-mono">{fmtNum(s.usage_rows || 0)}</td>
                  <td className="px-5 py-3 text-right font-mono">{fmtNum(s.cost_rows || 0)}</td>
                  <td className="px-5 py-3 text-right font-mono font-bold">{fmtNum(s.total_tokens || 0)}</td>
                  <td className="px-5 py-3 text-right font-mono font-bold text-[#002FA7]">{fmtUSD(s.total_cost_usd || 0)}</td>
                  <td className="px-5 py-3 text-right">
                    <span
                      className={`text-[10px] font-mono font-bold uppercase tracking-[0.15em] px-2 py-0.5 border ${
                        s.status === "ok"
                          ? "border-[#34C759]/40 text-[#166534] bg-[#34C759]/10"
                          : s.status === "failed"
                          ? "border-[#FF3B30]/40 text-[#B91C1C] bg-[#FF3B30]/10"
                          : "border-[#FFCC00]/40 text-[#9A6800] bg-[#FFCC00]/10"
                      }`}
                    >
                      {s.status}
                    </span>
                  </td>
                </tr>
              ))}
              {syncs.length === 0 && (
                <tr>
                  <td colSpan={8} className="px-5 py-8 text-center text-sm text-slate-500 font-mono">
                    No syncs yet
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      <div className="mt-8 text-[11px] font-mono text-slate-500">
        Tip: once a sync completes, head over to the{" "}
        <button
          type="button"
          onClick={() => navigate("/")}
          className="underline underline-offset-2 hover:text-slate-900"
        >
          Overview dashboard
        </button>{" "}
        to download a CSV snapshot from the Export menu.
      </div>
    </div>
  );
}

function Field({ label, value }) {
  return (
    <div>
      <div className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500">{label}</div>
      <div className="mt-1 text-sm">{value}</div>
    </div>
  );
}

function Metric({ label, value, sub, accent }) {
  return (
    <div className={`surface p-5 ${accent ? "bg-[#05050A] text-white border-[#05050A]" : ""}`}>
      <div className={`text-[10px] uppercase tracking-[0.2em] font-bold ${accent ? "text-slate-400" : "text-slate-500"}`}>
        {label}
      </div>
      <div className={`mt-3 kpi-number text-3xl ${accent ? "text-white" : "text-slate-950"}`}>{value}</div>
      {sub && (
        <div className={`mt-2 text-[11px] font-mono ${accent ? "text-slate-400" : "text-slate-500"}`}>{sub}</div>
      )}
    </div>
  );
}

function nextRun() {
  const now = new Date();
  const target = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate(), 2, 0, 0));
  if (target <= now) target.setUTCDate(target.getUTCDate() + 1);
  return target.toLocaleString(undefined, {
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    timeZone: "UTC",
    timeZoneName: "short",
  });
}
