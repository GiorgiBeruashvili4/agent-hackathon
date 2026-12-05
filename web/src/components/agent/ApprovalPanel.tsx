import { useState } from "react";
import { submitApprovalDecision } from "./agentApi";
import type {
  ApprovalDecision,
  ApprovalEvent,
} from "./types";

interface ApprovalPanelProps {
  approval: ApprovalEvent;
  onApprovalDecision?: (
    decision: ApprovalDecision,
    approval: ApprovalEvent,
    reason?: string,
  ) => Promise<void>;
}

export default function ApprovalPanel({
  approval,
  onApprovalDecision,
}: ApprovalPanelProps) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [decisionMade, setDecisionMade] = useState<ApprovalDecision | null>(null);
  const canDecide =
    decisionMade === null &&
    (["pending_approval", "ask_human"].includes(approval.status.toLowerCase()) ||
      (approval.status.toLowerCase() === "submitted" &&
        Boolean(approval.approval_id || approval.request_id)));

  const decide = async (decision: ApprovalDecision) => {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      if (onApprovalDecision) {
        await onApprovalDecision(decision, approval, reason);
      } else {
        await submitApprovalDecision(approval, decision, reason);
      }
      setDecisionMade(decision);
      setMessage(
        decision === "approve"
          ? "დამტკიცების გადაწყვეტილება გაიგზავნა."
          : "უარყოფის გადაწყვეტილება გაიგზავნა.",
      );
    } catch (requestError) {
      setError(
        requestError instanceof Error
          ? requestError.message
          : "გადაწყვეტილების გაგზავნა ვერ მოხერხდა.",
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="rounded-3xl border border-indigo-200 bg-indigo-50/60 p-5 shadow-sm">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-lg font-bold text-slate-900">შესყიდვის დადასტურება</h2>
          <p className="mt-1 text-sm text-slate-600">
            {statusDescription(approval.status, decisionMade)}
          </p>
        </div>
        <span className={`rounded-full px-3 py-1 text-xs font-bold ${statusStyle(approval.status, decisionMade)}`}>
          {statusLabel(approval.status, decisionMade)}
        </span>
      </div>

      {(approval.approval_id || approval.request_id) && (
        <p className="mt-3 break-all text-xs text-slate-500">
          {approval.approval_id && <>დამტკიცების ID: {approval.approval_id}</>}
          {approval.request_id && <> · მოთხოვნის ID: {approval.request_id}</>}
        </p>
      )}

      {canDecide && (
        <>
          <label htmlFor="approval-reason" className="mt-4 block text-sm font-medium text-slate-700">
            კომენტარი (არასავალდებულო)
          </label>
          <textarea
            id="approval-reason"
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            maxLength={1000}
            rows={2}
            className="mt-2 w-full resize-y rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm"
            placeholder="შეგიძლია მიუთითო გადაწყვეტილების მიზეზი"
          />
          <div className="mt-4 flex flex-wrap gap-3">
            <button
              type="button"
              onClick={() => void decide("approve")}
              disabled={busy}
              className="rounded-xl bg-emerald-600 px-4 py-3 text-sm font-bold text-white transition hover:bg-emerald-700 disabled:opacity-50"
            >
              {busy ? "იგზავნება..." : "დაადასტურე გადახდა"}
            </button>
            <button
              type="button"
              onClick={() => void decide("reject")}
              disabled={busy}
              className="rounded-xl border border-rose-300 bg-white px-4 py-3 text-sm font-bold text-rose-700 transition hover:bg-rose-50 disabled:opacity-50"
            >
              უარყოფა
            </button>
          </div>
        </>
      )}

      {message && <p className="mt-3 text-sm font-medium text-emerald-800">{message}</p>}
      {error && <p role="alert" className="mt-3 text-sm font-medium text-rose-700">{error}</p>}
    </section>
  );
}

function statusLabel(status: string, localDecision: ApprovalDecision | null): string {
  if (localDecision === "approve") return "გადაწყვეტილება გაიგზავნა";
  if (localDecision === "reject") return "უარყოფა გაიგზავნა";
  const labels: Record<string, string> = {
    submitted: "მოთხოვნა გაიგზავნა",
    pending_approval: "დამტკიცებას ელოდება",
    ask_human: "საჭიროა ადამიანის შემოწმება",
    approved: "დამტკიცებულია",
    rejected: "უარყოფილია",
    denied: "Guard-მა უარყო",
    cancelled: "გაუქმებულია",
  };
  return labels[status.toLowerCase()] ?? `სტატუსი: ${status}`;
}

function statusStyle(
  status: string,
  localDecision: ApprovalDecision | null,
): string {
  if (localDecision === "approve" || status.toLowerCase() === "approved") {
    return "bg-emerald-100 text-emerald-800";
  }
  if (
    localDecision === "reject" ||
    ["rejected", "denied"].includes(status.toLowerCase())
  ) {
    return "bg-rose-100 text-rose-800";
  }
  return "bg-amber-100 text-amber-800";
}

function statusDescription(
  status: string,
  localDecision: ApprovalDecision | null,
): string {
  if (localDecision === "approve") return "დამტკიცების გადაწყვეტილება Control-ს გაეგზავნა.";
  if (localDecision === "reject") return "უარყოფის გადაწყვეტილება Control-ს გაეგზავნა.";
  if (status.toLowerCase() === "approved") return "შესყიდვის მოთხოვნა დამტკიცებულია.";
  if (status.toLowerCase() === "rejected") return "შესყიდვის მოთხოვნა უარყოფილია.";
  if (status.toLowerCase() === "denied") return "Guard-მა მოთხოვნა უარყო.";
  if (status.toLowerCase() === "cancelled") return "შესყიდვის მოთხოვნა გაუქმებულია.";
  return "გადაამოწმე შედარების ცხრილი და მიუთითე გადაწყვეტილება.";
}
