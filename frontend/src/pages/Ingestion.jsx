import { useEffect, useState } from "react";
import { fetchRecentEvents, fetchSourceMix, ingestUsage, API } from "@/lib/api";
import { fmtDate, fmtNum, fmtUSD } from "@/lib/format";
import { Copy, Check, Send } from "lucide-react";
import { INGEST } from "@/constants/testIds";
import { toast } from "sonner";

const SOURCE_TABS = [
  { key: "ALL", label: "All" },
  { key: "API", label: "API" },
  { key: "OTEL", label: "OTEL" },
];

const apiSnippet = (endpoint) => `curl -X POST '${endpoint}/api/ingest/usage' \\
  -H 'Content-Type: application/json' \\
  -d '{
    "user_email": "alex.chen@acme.dev",
    "model": "claude-sonnet-4-5",
    "input_tokens": 12400,
    "output_tokens": 3200,
    "cache_read_tokens": 800,
    "cache_creation_tokens": 0,
    "session_id": "sess_demo_001"
  }'`;

const otelSnippet = (endpoint) => `curl -X POST '${endpoint}/api/otel-receiver/v1/ingest' \\
  -H 'Content-Type: application/json' \\
  -d '{
    "resource_attributes": {
      "user.email": "alex.chen@acme.dev",
      "department": "Engineering",
      "team.id": "platform"
    },
    "metrics": [
      {
        "metric_name": "claude_code.token.usage",
        "value": 12400,
        "attributes": {"type": "input", "model": "claude-sonnet-4-5", "session.id": "sess_otel_42"}
      },
      {
        "metric_name": "claude_code.token.usage",
        "value": 3200,
        "attributes": {"type": "output", "model": "claude-sonnet-4-5", "session.id": "sess_otel_42"}
      }
    ]
  }'`;

function CopyButton({ text, testid }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      data-testid={testid}
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
          setCopied(true);
          toast.success("Copied to clipboard");
          setTimeout(() => setCopied(false), 1500);
        } catch {
          toast.error("Clipboard blocked by browser");
        }
      }}
      className="absolute top-3 right-3 border border-slate-700 bg-[#0F1F1A]/80 px-2.5 py-1.5 text-[10px] uppercase tracking-[0.15em] font-bold text-slate-300 hover:text-white hover:border-slate-400 transition flex items-center gap-1.5"
    >
      {copied ? <Check size={11} /> : <Copy size={11} />}
      {copied ? "Copied" : "Copy"}
    </button>
  );
}

function Terminal({ children }) {
  return (
    <pre className="terminal relative p-5 overflow-x-auto whitespace-pre">
      {children}
    </pre>
  );
}

function highlightedCurl(snippet) {
  // Lightweight syntax-ish highlighting: keep mono terminal mood.
  const lines = snippet.split("\n");
  return lines.map((line, i) => {
    let cls = "";
    if (line.trim().startsWith("#")) cls = "c";
    else if (line.startsWith("curl")) cls = "k";
    return (
      <div key={i} className={cls}>
        {line || "\u00A0"}
      </div>
    );
  });
}

export default function Ingestion() {
  const [events, setEvents] = useState([]);
  const [source, setSource] = useState("ALL");
  const [mix, setMix] = useState([]);
  const [testing, setTesting] = useState(false);
  const endpoint = process.env.REACT_APP_BACKEND_URL || "https://your-monitor.example.com";

  const load = () => {
    const arg = source === "ALL" ? undefined : source;
    fetchRecentEvents(50, arg).then(setEvents);
    fetchSourceMix(7).then(setMix);
  };

  useEffect(() => {
    load();
    const t = setInterval(load, 30000);
    return () => clearInterval(t);
  }, [source]);

  const fireTestPost = async () => {
    setTesting(true);
    try {
      const r = await ingestUsage({
        user_email: "alex.chen@acme.dev",
        model: "claude-sonnet-4-5",
        input_tokens: 12400,
        output_tokens: 3200,
        cache_read_tokens: 800,
      });
      toast.success(`Event recorded · ${r.event_id.slice(0, 8)}…`);
      load();
    } catch (e) {
      const msg = e?.response?.data?.detail || "Request failed";
      toast.error(typeof msg === "string" ? msg : "Request failed");
    } finally {
      setTesting(false);
    }
  };

  const apiCount = mix.find((m) => m.source === "API")?.events || 0;
  const otelCount = mix.find((m) => m.source === "OTEL")?.events || 0;

  return (
    <div className="px-8 py-8 md:px-10 lg:px-12 max-w-[1600px]">
      <div className="border-b border-slate-200 pb-6 mb-8">
        <div className="text-[10px] uppercase tracking-[0.25em] font-bold text-slate-500">Ingestion</div>
        <h1 className="font-heading text-4xl md:text-5xl font-black tracking-tighter mt-2 text-slate-950">
          Telemetry inbox
        </h1>
        <p className="text-sm text-slate-600 mt-2 max-w-2xl">
          Send token usage to this monitor over a direct REST API call, or via an OTLP-style metrics receiver that understands Claude Code&apos;s <span className="font-mono">claude_code.token.usage</span> and <span className="font-mono">claude_code.cost.usage</span> signals.
        </p>
      </div>

      {/* Source mix */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-4 mb-6">
        <div className="surface p-5">
          <div className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500">API events · 7d</div>
          <div className="kpi-number text-4xl mt-3">{fmtNum(apiCount)}</div>
        </div>
        <div className="surface p-5">
          <div className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500">OTEL events · 7d</div>
          <div className="kpi-number text-4xl mt-3">{fmtNum(otelCount)}</div>
        </div>
        <div className="surface p-5 flex flex-col justify-between">
          <div>
            <div className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500">Send a test event</div>
            <div className="text-xs text-slate-600 mt-2 leading-relaxed">
              Fires a POST against <span className="font-mono">/api/ingest/usage</span> using a seeded demo user.
            </div>
          </div>
          <button
            type="button"
            onClick={fireTestPost}
            disabled={testing}
            data-testid={INGEST.testPostBtn}
            className="mt-4 bg-[#0D3D2E] text-white px-4 py-2 text-xs uppercase tracking-[0.18em] font-bold flex items-center justify-center gap-2 hover:bg-[#0A2E22] transition disabled:opacity-50"
          >
            <Send size={12} /> {testing ? "Sending…" : "POST sample"}
          </button>
        </div>
      </div>

      {/* Snippets */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 mb-8">
        <div>
          <div className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500 mb-2">Direct REST API</div>
          <div className="relative">
            <CopyButton text={apiSnippet(endpoint)} testid={INGEST.copyApiSnippet} />
            <Terminal>{highlightedCurl(apiSnippet(endpoint))}</Terminal>
          </div>
        </div>
        <div>
          <div className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500 mb-2">OTEL metrics receiver</div>
          <div className="relative">
            <CopyButton text={otelSnippet(endpoint)} testid={INGEST.copyOtelSnippet} />
            <Terminal>{highlightedCurl(otelSnippet(endpoint))}</Terminal>
          </div>
        </div>
      </div>

      {/* Recent events */}
      <div className="surface">
        <div className="px-5 py-4 border-b border-slate-200 flex items-center justify-between">
          <div>
            <div className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500">Recent events</div>
            <div className="font-heading text-xl font-bold mt-1">Ingestion feed</div>
          </div>
          <div className="flex gap-1 border border-slate-200" data-testid={INGEST.sourceFilter}>
            {SOURCE_TABS.map((t) => (
              <button
                type="button"
                key={t.key}
                onClick={() => setSource(t.key)}
                data-testid={`source-${t.key}`}
                className={`px-3 py-1.5 text-xs uppercase tracking-[0.15em] font-bold transition-colors ${
                  source === t.key ? "bg-[#0F1F1A] text-white" : "bg-white text-slate-600 hover:text-slate-950"
                }`}
              >
                {t.label}
              </button>
            ))}
          </div>
        </div>
        <div className="table-wrap overflow-x-auto">
          <table data-testid={INGEST.eventsTable} className="w-full text-sm">
            <thead>
              <tr className="border-b-2 border-slate-900">
                <th className="px-5 py-3 text-[10px] uppercase tracking-[0.18em] font-bold text-left">When</th>
                <th className="px-5 py-3 text-[10px] uppercase tracking-[0.18em] font-bold text-left">Source</th>
                <th className="px-5 py-3 text-[10px] uppercase tracking-[0.18em] font-bold text-left">User</th>
                <th className="px-5 py-3 text-[10px] uppercase tracking-[0.18em] font-bold text-left">Model</th>
                <th className="px-5 py-3 text-[10px] uppercase tracking-[0.18em] font-bold text-right">In / Out</th>
                <th className="px-5 py-3 text-[10px] uppercase tracking-[0.18em] font-bold text-right">Total</th>
                <th className="px-5 py-3 text-[10px] uppercase tracking-[0.18em] font-bold text-right">Cost</th>
              </tr>
            </thead>
            <tbody>
              {events.map((e) => (
                <tr key={e.id} className="border-b border-slate-200 hover:bg-slate-50 transition-colors">
                  <td className="px-5 py-3 font-mono text-xs text-slate-600 whitespace-nowrap">{fmtDate(e.timestamp)}</td>
                  <td className="px-5 py-3">
                    <span
                      className={`text-[10px] font-mono font-bold px-2 py-0.5 border ${
                        e.source === "OTEL"
                          ? "border-[#0D3D2E]/30 text-[#0D3D2E] bg-[#0D3D2E]/5"
                          : "border-slate-300 text-slate-700 bg-slate-50"
                      }`}
                    >
                      {e.source}
                    </span>
                  </td>
                  <td className="px-5 py-3">
                    <div className="font-medium">{e.user_name || "—"}</div>
                    <div className="text-[10px] font-mono text-slate-500">{e.department_name} · {e.group_name}</div>
                  </td>
                  <td className="px-5 py-3 font-mono text-xs">{e.model}</td>
                  <td className="px-5 py-3 text-right font-mono text-xs text-slate-600">
                    {fmtNum(e.input_tokens)} / {fmtNum(e.output_tokens)}
                  </td>
                  <td className="px-5 py-3 text-right font-mono font-bold">{fmtNum(e.total_tokens)}</td>
                  <td className="px-5 py-3 text-right font-mono font-bold text-[#0D3D2E]">{fmtUSD(e.cost_usd)}</td>
                </tr>
              ))}
              {events.length === 0 && (
                <tr>
                  <td colSpan={7} className="px-5 py-8 text-center text-sm text-slate-500 font-mono">
                    No events yet
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
        <div className="px-5 py-3 border-t border-slate-200 text-[10px] uppercase tracking-[0.18em] text-slate-500 font-mono flex justify-between">
          <span>Auto-refresh · 30s</span>
          <span>Endpoint · <span className="text-slate-700">{API}</span></span>
        </div>
      </div>
    </div>
  );
}
