import { useEffect, useState } from "react";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
  DialogFooter,
} from "@/components/ui/dialog";
import { createBudgetRequest } from "@/lib/api";
import { toast } from "sonner";
import { fmtUSD } from "@/lib/format";

const REASONS = [
  "Increased team headcount",
  "New product launch / experiment",
  "Migration to Opus for higher quality",
  "End-of-quarter heavy usage",
  "Other",
];

export default function RequestModal({ budget, open, onOpenChange, onCreated }) {
  const [requested, setRequested] = useState(0);
  const [reason, setReason] = useState(REASONS[0]);
  const [justification, setJustification] = useState("");
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (budget) {
      const suggested = Math.round((budget.limit_usd || 1000) * 1.25);
      setRequested(suggested);
      setReason(REASONS[0]);
      setJustification("");
    }
  }, [budget]);

  if (!budget) return null;

  const delta = (requested || 0) - (budget.limit_usd || 0);

  const submit = async () => {
    if (!budget.manager_id) {
      toast.error("No manager linked to this group");
      return;
    }
    if (requested <= budget.limit_usd) {
      toast.error("Requested limit must exceed current");
      return;
    }
    setSubmitting(true);
    try {
      await createBudgetRequest({
        group_id: budget.scope_id,
        manager_id: budget.manager_id,
        requested_limit: Number(requested),
        reason,
        justification: justification || null,
      });
      toast.success("Request submitted");
      onCreated && onCreated();
      onOpenChange(false);
    } catch (e) {
      toast.error(e?.response?.data?.detail || "Request failed");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className="bg-white rounded-none border border-slate-300 p-0 max-w-lg"
        data-testid="request-modal"
      >
        <DialogHeader className="px-6 pt-6 pb-4 border-b border-slate-200">
          <DialogTitle className="font-heading text-2xl font-black tracking-tight">
            Request budget increase
          </DialogTitle>
          <DialogDescription className="text-sm text-slate-600">
            {budget.scope_name} · current monthly limit {fmtUSD(budget.limit_usd)}
          </DialogDescription>
        </DialogHeader>

        <div className="px-6 py-5 space-y-4">
          <label className="block">
            <span className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500">
              Requesting manager
            </span>
            <div className="mt-1.5 input-clean font-mono cursor-not-allowed bg-slate-50">
              {budget.manager_name || "—"}{" "}
              <span className="text-slate-400">· {budget.manager_email}</span>
            </div>
          </label>

          <label className="block">
            <span className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500">
              New monthly limit (USD)
            </span>
            <input
              type="number"
              min={budget.limit_usd + 1}
              step={50}
              value={requested}
              onChange={(e) => setRequested(Number(e.target.value))}
              data-testid="request-limit-input"
              className="input-clean w-full mt-1.5 font-mono text-lg"
            />
            <div className="text-[11px] font-mono text-slate-500 mt-1">
              Delta:{" "}
              <span className={`font-bold ${delta > 0 ? "text-[#0D3D2E]" : "text-slate-500"}`}>
                +{fmtUSD(Math.max(0, delta))}
              </span>
            </div>
          </label>

          <label className="block">
            <span className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500">
              Reason
            </span>
            <select
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              data-testid="request-reason-select"
              className="input-clean w-full mt-1.5"
            >
              {REASONS.map((r) => (
                <option key={r} value={r}>
                  {r}
                </option>
              ))}
            </select>
          </label>

          <label className="block">
            <span className="text-[10px] uppercase tracking-[0.2em] font-bold text-slate-500">
              Justification (optional)
            </span>
            <textarea
              rows={3}
              value={justification}
              onChange={(e) => setJustification(e.target.value)}
              data-testid="request-justification"
              className="input-clean w-full mt-1.5 resize-y"
              placeholder="Share any context that helps a reviewer approve quickly…"
            />
          </label>
        </div>

        <DialogFooter className="px-6 py-4 border-t border-slate-200 bg-slate-50 flex gap-2 sm:justify-end">
          <button
            type="button"
            onClick={() => onOpenChange(false)}
            className="px-4 py-2 border border-slate-200 text-xs uppercase tracking-[0.15em] font-bold hover:bg-white"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={submit}
            disabled={submitting}
            data-testid="request-submit"
            className="px-5 py-2 bg-[#0D3D2E] text-white text-xs uppercase tracking-[0.15em] font-bold hover:bg-[#0A2E22] transition disabled:opacity-50"
          >
            {submitting ? "Submitting…" : "Submit request"}
          </button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
