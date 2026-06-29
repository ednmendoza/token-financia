import { useEffect, useState } from "react";
import { fetchLive, fetchLiveFeed, fetchSimulator, toggleSimulator } from "@/lib/api";
import { fmtNum, fmtUSD, fmtDate } from "@/lib/format";
import { Activity, Pause, Play, Zap } from "lucide-react";

const REALTIME = {
  liveTokens: "live-tokens",
  liveCost: "live-cost",
  liveUsers: "live-users",
  liveOtel: "live-otel-events",
  liveFeed: "live-feed",
  simToggle: "simulator-toggle",
};

export default function RealtimeStrip() {
  const [snap, setSnap] = useState(null);
  const [feed, setFeed] = useState([]);
  const [simOn, setSimOn] = useState(true);

  useEffect(() => {
    let alive = true;
    const tick = async () => {
      try {
        const [s, f] = await Promise.all([fetchLive(10), fetchLiveFeed(10)]);
        if (alive) {
          setSnap(s);
          setFeed(f);
        }
      } catch {
        /* ignore polling error */
      }
    };
    fetchSimulator()
      .then((r) => alive && setSimOn(!!r.enabled))
      .catch(() => {});
    tick();
    const t = setInterval(tick, 5000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, []);

  const flipSim = async () => {
    try {
      const r = await toggleSimulator(!simOn);
      setSimOn(!!r.enabled);
    } catch {
      /* noop */
    }
  };

  return (
    <div className="surface border-l-2 border-l-[#34C759] mb-6">
      <div className="px-5 py-3 border-b border-slate-200 flex items-center justify-between bg-slate-50">
        <div className="flex items-center gap-2">
          <span className="relative flex h-2.5 w-2.5">
            <span className={`absolute inline-flex h-full w-full rounded-full ${simOn ? "bg-[#34C759]" : "bg-slate-400"} opacity-60 ${simOn ? "animate-ping" : ""}`} />
            <span className={`relative inline-flex h-2.5 w-2.5 rounded-full ${simOn ? "bg-[#34C759]" : "bg-slate-400"}`} />
          </span>
          <span className="text-[10px] uppercase tracking-[0.25em] font-bold">
            {simOn ? "Live OTEL stream" : "OTEL stream paused"}
          </span>
          <span className="text-[10px] font-mono text-slate-500">· last 10 min · polls 5s</span>
        </div>
        <button
          type="button"
          data-testid={REALTIME.simToggle}
          onClick={flipSim}
          className="border border-slate-200 px-3 py-1.5 text-[10px] uppercase tracking-[0.15em] font-bold hover:bg-white transition flex items-center gap-1.5"
          title="Toggle the demo OTEL emitter (writes 1-3 synthetic events every ~7s)"
        >
          {simOn ? <Pause size={11} /> : <Play size={11} />}
          {simOn ? "Pause stream" : "Resume stream"}
        </button>
      </div>

      <div className="grid grid-cols-2 md:grid-cols-4 lg:grid-cols-5">
        <RealtimeCell label="Tokens / 10m" value={fmtNum(snap?.tokens || 0)} testid={REALTIME.liveTokens} />
        <RealtimeCell label="Cost / 10m" value={fmtUSD(snap?.cost_usd || 0)} testid={REALTIME.liveCost} accent />
        <RealtimeCell label="Active users" value={fmtNum(snap?.active_users || 0)} testid={REALTIME.liveUsers} />
        <RealtimeCell label="OTEL events" value={fmtNum(snap?.otel_events || 0)} testid={REALTIME.liveOtel} icon={<Zap size={13} className="text-[#0D3D2E]" />} />
        <div className="hidden lg:flex flex-col px-5 py-4 border-l border-slate-200 min-w-0">
          <div className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500">Top live spender</div>
          {snap?.top_user ? (
            <>
              <div className="kpi-number text-lg mt-2 truncate">{snap.top_user.name}</div>
              <div className="text-[11px] font-mono text-slate-500 mt-1">{fmtUSD(snap.top_user.spent_usd)} · {fmtNum(snap.top_user.tokens)} tok</div>
            </>
          ) : (
            <div className="text-xs font-mono text-slate-400 mt-2">— idle —</div>
          )}
        </div>
      </div>

      <div className="border-t border-slate-200 px-5 py-3 flex items-center gap-3">
        <Activity size={12} className="text-slate-400" />
        <span className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500">Live feed</span>
        <div data-testid={REALTIME.liveFeed} className="flex-1 flex items-center gap-3 overflow-hidden">
          <div className="flex gap-3 animate-[scroll_30s_linear_infinite] whitespace-nowrap text-xs font-mono">
            {[...feed, ...feed].map((e, i) => (
              <span key={i} className="flex items-center gap-1.5">
                <span
                  className={`inline-block w-1.5 h-1.5 ${
                    e.source === "OTEL" ? "bg-[#0D3D2E]" : "bg-slate-400"
                  }`}
                />
                <span className="text-slate-700">{e.user_name || "—"}</span>
                <span className="text-slate-400">·</span>
                <span className="text-slate-500">{e.model}</span>
                <span className="text-slate-400">·</span>
                <span className="font-bold text-slate-950">{fmtNum(e.total_tokens)}</span>
                <span className="text-slate-400">·</span>
                <span className="text-[10px] text-slate-400">{fmtDate(e.timestamp)}</span>
                <span className="text-slate-300 mx-2">|</span>
              </span>
            ))}
          </div>
        </div>
      </div>
      <style>{`
        @keyframes scroll {
          from { transform: translateX(0); }
          to { transform: translateX(-50%); }
        }
      `}</style>
    </div>
  );
}

function RealtimeCell({ label, value, testid, accent, icon }) {
  return (
    <div
      data-testid={testid}
      className={`px-5 py-4 border-l border-slate-200 first:border-l-0 ${accent ? "bg-[#0F1F1A] text-white border-l-[#0F1F1A]" : ""}`}
    >
      <div className={`text-[10px] uppercase tracking-[0.2em] font-bold flex items-center gap-2 ${accent ? "text-slate-400" : "text-slate-500"}`}>
        {label} {icon}
      </div>
      <div className="kpi-number text-2xl mt-2">{value}</div>
    </div>
  );
}
