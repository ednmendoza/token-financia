import { NavLink, Outlet, useLocation } from "react-router-dom";
import { LayoutDashboard, Inbox, Terminal, RefreshCw, Wallet, Plug, Cable } from "lucide-react";
import { NAV } from "@/constants/testIds";
import { http } from "@/lib/api";
import { toast } from "sonner";
import { useState } from "react";

const navItems = [
  { to: "/", label: "Overview", icon: LayoutDashboard, testid: NAV.dashboard, end: true },
  { to: "/budgets", label: "Budgets", icon: Wallet, testid: NAV.budgets },
  { to: "/ingestion", label: "Ingestion", icon: Inbox, testid: NAV.ingestion },
  { to: "/otel-setup", label: "OTEL Setup", icon: Terminal, testid: NAV.otel },
  { to: "/anthropic-sync", label: "Anthropic Sync", icon: Plug, testid: NAV.anthropic },
  { to: "/integrations", label: "Integrations", icon: Cable, testid: NAV.integrations },
];

export default function AppShell() {
  const { pathname } = useLocation();
  const [reseeding, setReseeding] = useState(false);

  const reseed = async () => {
    if (reseeding) return;
    if (!window.confirm("Reseed will wipe all current data and regenerate the demo organisation. Continue?")) return;
    setReseeding(true);
    try {
      await http.post("/admin/reseed");
      toast.success("Demo data regenerated");
      setTimeout(() => window.location.reload(), 600);
    } catch (e) {
      toast.error("Reseed failed");
    } finally {
      setReseeding(false);
    }
  };

  return (
    <div className="min-h-screen flex">
      {/* Sidebar */}
      <aside className="w-64 border-r border-slate-200 bg-white flex flex-col">
        <div className="px-6 py-6 border-b border-slate-200">
          <div className="flex items-center gap-2">
            <div className="w-8 h-8 bg-[#0D3D2E] flex items-center justify-center">
              <span className="text-white font-heading font-black text-sm">T</span>
            </div>
            <div>
              <div className="font-heading font-black text-base tracking-tight leading-none">TOKEN.MONITOR</div>
              <div className="text-[10px] uppercase tracking-[0.2em] text-slate-500 mt-1">Claude usage observability</div>
            </div>
          </div>
        </div>

        <nav className="flex-1 py-4">
          <div className="px-6 mb-2 text-[10px] uppercase tracking-[0.2em] text-slate-400 font-bold">Navigation</div>
          {navItems.map((item) => {
            const Icon = item.icon;
            const active = item.end ? pathname === item.to : pathname.startsWith(item.to);
            return (
              <NavLink
                key={item.to}
                to={item.to}
                end={item.end}
                data-testid={item.testid}
                className={`nav-link flex items-center gap-3 text-sm ${active ? "active" : ""}`}
              >
                <Icon size={16} strokeWidth={1.75} />
                <span>{item.label}</span>
              </NavLink>
            );
          })}
        </nav>

        <div className="p-4 border-t border-slate-200">
          <button
            type="button"
            data-testid={NAV.reseed}
            onClick={reseed}
            disabled={reseeding}
            className="w-full text-xs uppercase tracking-[0.18em] font-bold border border-slate-200 px-3 py-2 hover:border-slate-400 hover:bg-slate-50 transition flex items-center justify-center gap-2 disabled:opacity-50"
          >
            <RefreshCw size={12} className={reseeding ? "animate-spin" : ""} />
            {reseeding ? "Reseeding…" : "Reseed demo"}
          </button>
          <div className="text-[10px] text-slate-400 mt-3 leading-relaxed">
            Built to monitor <span className="font-mono text-slate-600">claude_code.token.usage</span> via OTEL or direct API.
          </div>
        </div>
      </aside>

      {/* Main */}
      <main className="flex-1 min-w-0">
        <Outlet />
      </main>
    </div>
  );
}
