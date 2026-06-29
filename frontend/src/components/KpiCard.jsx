export default function KpiCard({ label, value, sub, accent = false, testid }) {
  return (
    <div
      data-testid={testid}
      className={`surface p-5 ${accent ? "bg-[#0F1F1A] text-white border-[#0F1F1A]" : ""}`}
    >
      <div className={`text-[10px] uppercase tracking-[0.2em] font-bold ${accent ? "text-slate-400" : "text-slate-500"}`}>
        {label}
      </div>
      <div className="mt-4 kpi-number text-4xl leading-none">{value}</div>
      {sub ? (
        <div className={`mt-3 text-xs font-mono ${accent ? "text-slate-400" : "text-slate-500"}`}>
          {sub}
        </div>
      ) : null}
    </div>
  );
}
