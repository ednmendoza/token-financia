import { useState } from "react";
import { Download, ChevronDown } from "lucide-react";
import { downloadExport } from "@/lib/api";
import { toast } from "sonner";

const OPTIONS = [
  { key: "utilization", label: "Utilization · by user", path: "/export/utilization.csv?dimension=user&days=30", file: "utilization-user-30d.csv" },
  { key: "util-dept", label: "Utilization · by department", path: "/export/utilization.csv?dimension=department&days=30", file: "utilization-department-30d.csv" },
  { key: "util-group", label: "Utilization · by group", path: "/export/utilization.csv?dimension=group&days=30", file: "utilization-group-30d.csv" },
  { key: "budgets", label: "Budgets snapshot", path: "/export/budgets.csv", file: "budgets-snapshot.csv" },
  { key: "events", label: "Raw events (last 500)", path: "/export/events.csv?limit=500", file: "events.csv" },
];

export default function ExportMenu({ testid = "export-menu" }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(null);

  const handle = async (opt) => {
    setBusy(opt.key);
    setOpen(false);
    try {
      await downloadExport(opt.path, opt.file);
      toast.success(`Downloaded ${opt.file}`);
    } catch (e) {
      toast.error("Export failed");
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="relative" data-testid={testid}>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="border border-slate-200 px-3 py-2 text-xs uppercase tracking-[0.15em] font-bold hover:bg-slate-50 flex items-center gap-1.5"
        data-testid="export-toggle"
      >
        <Download size={12} /> Export <ChevronDown size={11} className={open ? "rotate-180 transition-transform" : "transition-transform"} />
      </button>
      {open && (
        <>
          <div className="fixed inset-0 z-10" onClick={() => setOpen(false)} />
          <div className="absolute right-0 top-full mt-1 z-20 bg-white border border-slate-200 shadow-lg min-w-[240px]">
            {OPTIONS.map((opt) => (
              <button
                type="button"
                key={opt.key}
                onClick={() => handle(opt)}
                disabled={busy === opt.key}
                data-testid={`export-${opt.key}`}
                className="w-full text-left px-4 py-2.5 text-xs hover:bg-slate-50 border-b border-slate-100 last:border-b-0 flex items-center justify-between gap-3 disabled:opacity-50"
              >
                <span>{opt.label}</span>
                <span className="text-[10px] uppercase tracking-[0.15em] font-bold text-slate-400">
                  {busy === opt.key ? "…" : "CSV"}
                </span>
              </button>
            ))}
          </div>
        </>
      )}
    </div>
  );
}
