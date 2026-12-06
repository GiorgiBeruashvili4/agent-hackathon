import { useEffect, useState } from "react";
import { controlEndpoint } from "../agent/agentApi";

interface AuditRecord {
  event_id?: string;
  timestamp?: string;
  actor?: string;
  event_type?: string;
  payload?: Record<string, unknown>;
}

interface AuditSnapshot {
  events: AuditRecord[];
  verification: unknown;
}

interface LiveAuditPanelProps {
  refreshKey: number;
}

export default function LiveAuditPanel({ refreshKey }: LiveAuditPanelProps) {
  const [snapshot, setSnapshot] = useState<AuditSnapshot | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");

    fetch(controlEndpoint("/audit?limit=100"), { signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) {
          throw new Error(`Control /audit შეცდომა (${response.status}).`);
        }
        return (await response.json()) as unknown;
      })
      .then((data) => {
        if (!isRecord(data) || !Array.isArray(data.events)) {
          throw new Error("Control-ის audit პასუხის ფორმატი არასწორია.");
        }
        setSnapshot({
          events: data.events.filter(isAuditRecord),
          verification: data.verification,
        });
      })
      .catch((requestError: unknown) => {
        if (controller.signal.aborted) return;
        setError(
          requestError instanceof Error
            ? requestError.message
            : "ცოცხალი audit ჩანაწერების ჩატვირთვა ვერ მოხერხდა.",
        );
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });

    return () => controller.abort();
  }, [refreshKey]);

  const isValid =
    isRecord(snapshot?.verification) &&
    typeof snapshot.verification.valid === "boolean"
      ? snapshot.verification.valid
      : null;

  return (
    <section className="rounded-3xl border border-slate-200 bg-white p-5 shadow-sm">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-xs font-bold uppercase tracking-wide text-emerald-700">
            Live Control Data
          </p>
          <h2 className="mt-1 text-lg font-bold text-slate-900">ცოცხალი audit log</h2>
        </div>
        {isValid !== null && (
          <span
            className={`rounded-full px-3 py-1 text-xs font-semibold ${
              isValid
                ? "bg-emerald-50 text-emerald-800"
                : "bg-rose-50 text-rose-800"
            }`}
          >
            {isValid ? "Audit ჯაჭვი ვალიდურია" : "Audit ჯაჭვი დაზიანებულია"}
          </span>
        )}
      </header>

      {loading && (
        <p className="mt-4 text-sm text-slate-500">Control audit იტვირთება...</p>
      )}
      {error && (
        <p role="alert" className="mt-4 rounded-xl bg-rose-50 p-3 text-sm text-rose-800">
          {error}
        </p>
      )}
      {!loading && !error && snapshot?.events.length === 0 && (
        <p className="mt-4 rounded-xl bg-slate-50 p-4 text-sm text-slate-500">
          Control-ში audit მოვლენები ჯერ არ არის.
        </p>
      )}
      {snapshot && snapshot.events.length > 0 && (
        <ol className="mt-4 max-h-96 space-y-3 overflow-y-auto">
          {snapshot.events
            .slice()
            .reverse()
            .map((item, index) => (
              <li
                key={item.event_id ?? `${item.event_type}-${index}`}
                className="rounded-xl border border-slate-200 bg-slate-50 p-3"
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="min-w-0">
                    <strong className="text-sm text-slate-900">
                      {auditEventLabel(item.event_type)}
                    </strong>
                    <p className="mt-1 break-all text-[11px] leading-4 text-slate-600">
                      {auditIdentifiers(item.payload)}
                    </p>
                  </div>
                  <div className="flex shrink-0 flex-col items-end gap-1">
                    {auditStatus(item.payload) && (
                      <span className={`rounded-full px-2.5 py-1 text-[10px] font-bold ${
                        auditStatusStyle(item.payload)
                      }`}>
                        {auditStatus(item.payload)}
                      </span>
                    )}
                    {item.timestamp && (
                      <time className="text-[10px] text-slate-500">
                        {new Date(item.timestamp).toLocaleString("ka-GE")}
                      </time>
                    )}
                  </div>
                </div>
                {item.actor && (
                  <p className="mt-1 text-xs text-slate-600">მოქმედი: {item.actor}</p>
                )}
                {item.payload && (
                  <details className="mt-2 border-t border-slate-200 pt-2">
                    <summary className="w-fit cursor-pointer text-xs font-medium text-slate-600 underline decoration-dotted underline-offset-2">
                      Raw payload · დეტალები
                    </summary>
                    <pre className="mt-2 max-h-32 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-white p-2 font-mono text-[10px] leading-4 text-slate-700">
                      {JSON.stringify(item.payload, null, 2)}
                    </pre>
                  </details>
                )}
              </li>
            ))}
        </ol>
      )}
    </section>
  );
}

function isAuditRecord(value: unknown): value is AuditRecord {
  return isRecord(value);
}

function auditEventLabel(eventType: string | undefined): string {
  const labels: Record<string, string> = {
    "mandate.accepted": "მანდატი მიღებულია",
    "mandate.rejected": "მანდატი უარყოფილია",
    "purchase.denied": "შესყიდვა უარყოფილია",
    "purchase.evaluated": "Guard-ის გადაწყვეტილება",
    "order.awaiting_human": "დადასტურებას ელოდება",
    "order.approved": "შეკვეთა დამტკიცებულია",
    "order.rejected": "შეკვეთა უარყოფილია",
    "order.merchant_order_created": "მაღაზიაში შეკვეთა შეიქმნა",
    "order.delivery_verdict": "მიწოდების შემოწმება დასრულდა",
  };
  return eventType
    ? labels[eventType] ?? eventType.replace(/\./g, " · ")
    : "Audit მოვლენა";
}

function auditIdentifiers(payload: Record<string, unknown> | undefined): string {
  if (!payload) return "მოვლენის შეჯამება მიუწვდომელია.";
  const fields = [
    ["მანდატი", payload.mandate_id],
    ["შეკვეთა", payload.order_id],
    ["მოთხოვნა", payload.request_id],
  ].filter((field): field is [string, string] => typeof field[1] === "string");
  return fields.length
    ? fields.map(([label, value]) => `${label}: ${value}`).join(" · ")
    : "იდენტიფიკატორი payload-ში მითითებული არ არის.";
}

function auditStatus(payload: Record<string, unknown> | undefined): string {
  if (!payload) return "";
  const rawStatus =
    stringValue(payload.decision) ??
    stringValue(payload.state) ??
    stringValue(payload.status);
  if (!rawStatus) return "";
  const labels: Record<string, string> = {
    allow: "ALLOW · დაშვებულია",
    approved: "დამტკიცებულია",
    approve: "დამტკიცებულია",
    ask_human: "ASK_HUMAN · დასტურს ელოდება",
    deny: "DENY · უარყოფილია",
    denied: "DENY · უარყოფილია",
    reject: "უარყოფილია",
    rejected: "უარყოფილია",
    pending_approval: "დამტკიცებას ელოდება",
    awaiting_human: "დასტურს ელოდება",
    payment_locked: "თანხა დაბლოკილია",
    released: "გადახდილია",
    refunded: "დაბრუნებულია",
    delivered: "მიწოდებულია",
    delivery_verified: "მიწოდება დადასტურებულია",
  };
  return labels[rawStatus.toLowerCase()] ?? rawStatus.replace(/_/g, " ");
}

function auditStatusStyle(payload: Record<string, unknown> | undefined): string {
  const status = auditStatus(payload).toLowerCase();
  if (status.includes("deny") || status.includes("უარყოფ")) {
    return "bg-rose-100 text-rose-800";
  }
  if (
    status.includes("ask_human") ||
    status.includes("დასტურს ელოდება") ||
    status.includes("დამტკიცებას ელოდება")
  ) {
    return "bg-amber-100 text-amber-800";
  }
  return "bg-emerald-100 text-emerald-800";
}

function stringValue(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
