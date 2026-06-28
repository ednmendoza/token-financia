export default function KpiCard({ label, value, sub, accent = false, testid }) {
  return (
    <div
      data-testid={testid}
      className={`surface p-5 ${accent ? "bg-[#05050A] text-white border-[#05050A]" : ""}`}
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
