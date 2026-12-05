import { useCallback, useEffect, useState } from "react";

const AUDIT_URL = "http://localhost:8002/audit";
const VERIFY_URL = "http://localhost:8002/audit/verify";
const TAMPER_URL = "http://localhost:8002/audit/tamper-demo";

const EVENT_LABELS = {
  ORDER_CREATED: "შეკვეთა შეიქმნა",
  PAYMENT_LOCKED: "თანხა დაიბლოკა",
  ORDER_REVIEW: "შეკვეთა მოწმდება",
  AUDIT_TAMPER_DEMO: "აუდიტის ჩანაწერის გაყალბების ტესტი",
};

class AuditResponseError extends Error {}

function mockAuditEvents() {
  const now = Date.now();
  return [
    {
      id: "mock-order-created",
      timestamp: new Date(now - 180_000).toISOString(),
      event_type: "ORDER_CREATED",
      decision: "ALLOW",
      order_id: "TC-1042",
      actor: "მომხმარებელი",
      message: "შეკვეთა შეიქმნა წარმატებით",
    },
    {
      id: "mock-payment-locked",
      timestamp: new Date(now - 120_000).toISOString(),
      event_type: "PAYMENT_LOCKED",
      decision: "ALLOW",
      order_id: "TC-1042",
      actor: "TrustCart",
      message: "თანხა უსაფრთხოდ დაიბლოკა Escrow-ში",
    },
    {
      id: "mock-deny",
      timestamp: new Date(now - 60_000).toISOString(),
      event_type: "ORDER_REVIEW",
      decision: "DENY",
      order_id: "TC-1043",
      actor: "Guard",
      rule_ids: ["GUARD_RISK_REVIEW", "PAYMENT_LIMIT"],
      reasons: [
        "გადახდის მცდელობა საჭიროებს დამატებით შემოწმებას",
        "შეკვეთის თანხა აღემატება დაშვებულ ლიმიტს",
      ],
    },
  ];
}

function auditItems(data) {
  if (Array.isArray(data)) return data;
  const items = data.events ?? data.audit_events ?? data.audit_log ?? data.items;
  if (!Array.isArray(items)) {
    throw new Error("აუდიტის ჩანაწერების ფორმატი არასწორია");
  }
  return items;
}

function integrityIsValid(data) {
  if (typeof data === "boolean") return data;
  for (const key of [
    "valid",
    "is_valid",
    "integrity",
    "integrity_valid",
    "chain_valid",
    "verified",
  ]) {
    if (typeof data[key] === "boolean") return data[key];
  }
  if (typeof data.tampered === "boolean") return !data.tampered;
  const status = String(
    data.status ?? (typeof data.integrity === "string" ? data.integrity : ""),
  ).toLowerCase();
  if (["valid", "ok", "verified", "intact"].includes(status)) return true;
  if (["invalid", "tampered", "failed", "broken"].includes(status)) return false;
  return false;
}

function displayTime(value) {
  if (value == null) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? String(value)
    : date.toLocaleString("ka-GE");
}

function eventDecision(event) {
  return String(event.decision ?? event.action ?? event.event_type ?? event.type ?? "")
    .toUpperCase();
}

function reasonsList(reasons) {
  if (Array.isArray(reasons)) return reasons;
  return reasons ? [reasons] : [];
}

export default function AuditPanel({ refreshKey = 0 }) {
  const [events, setEvents] = useState([]);
  const [isValid, setIsValid] = useState(true);
  const [isMock, setIsMock] = useState(false);
  const [loading, setLoading] = useState(true);
  const [tampering, setTampering] = useState(false);
  const [errorMessage, setErrorMessage] = useState("");

  const refreshAudit = useCallback(async (signal) => {
    const [auditResponse, verifyResponse] = await Promise.all([
      fetch(AUDIT_URL, { signal }),
      fetch(VERIFY_URL, { signal }),
    ]);
    if (!auditResponse.ok || !verifyResponse.ok) {
      throw new AuditResponseError("Control სერვისმა აუდიტის მოთხოვნა ვერ დაამუშავა");
    }
    const [auditData, verifyData] = await Promise.all([
      auditResponse.json(),
      verifyResponse.json(),
    ]);
    setEvents(auditItems(auditData));
    setIsValid(integrityIsValid(verifyData));
    setIsMock(false);
    setErrorMessage("");
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    let active = true;
    setLoading(true);
    refreshAudit(controller.signal)
      .catch((error) => {
        if (!active || controller.signal.aborted) return;
        if (!(error instanceof AuditResponseError)) {
          setEvents(mockAuditEvents());
          setIsValid(true);
          setIsMock(true);
        } else {
          setErrorMessage(error.message);
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
      controller.abort();
    };
  }, [refreshAudit, refreshKey]);

  const tamperAudit = async () => {
    setTampering(true);
    try {
      const response = await fetch(TAMPER_URL, { method: "POST" });
      if (!response.ok) {
        throw new AuditResponseError("Control სერვისმა გაყალბების ტესტი ვერ შეასრულა");
      }
      await refreshAudit();
      setErrorMessage("");
    } catch (error) {
      if (!(error instanceof AuditResponseError)) {
        setEvents((currentEvents) => [
          ...currentEvents,
          {
            id: `mock-tamper-${Date.now()}`,
            timestamp: new Date().toISOString(),
            event_type: "AUDIT_TAMPER_DEMO",
            decision: "DENY",
            order_id: "TC-1043",
            actor: "ტესტი",
            rule_ids: ["AUDIT_CHAIN_TAMPERED"],
            reasons: ["აუდიტის ჩანაწერი შეიცვალა; ჯაჭვის მთლიანობა დაირღვა"],
          },
        ]);
        setIsMock(true);
        setIsValid(false);
      } else {
        setErrorMessage(error.message);
      }
    } finally {
      setTampering(false);
    }
  };

  return (
    <section
      aria-live="polite"
      className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm"
    >
      <header className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-lg font-semibold text-slate-900">აუდიტის ჟურნალი</h2>
        <span
          className={`rounded-full px-3 py-1 text-sm font-medium ${
            isValid
              ? "bg-green-50 text-green-800"
              : "bg-red-50 text-red-800"
          }`}
        >
          {isValid
            ? "✅ აუდიტის ჯაჭვი უცვლელია"
            : "❌ აღმოჩენილია ჩანაწერის გაყალბება!"}
        </span>
      </header>

      {isMock && (
        <p className="mt-3 rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-900">
          სატესტო/Mock მონაცემები
        </p>
      )}

      {loading && (
        <p className="mt-4 text-sm text-slate-500">აუდიტის ჩანაწერები იტვირთება...</p>
      )}

      {errorMessage && (
        <p className="mt-3 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-800">
          {errorMessage}
        </p>
      )}

      <ul className="mt-4 space-y-3">
        {events.map((event, index) => {
          const denied = eventDecision(event) === "DENY";
          const reasons = reasonsList(event.reasons);
          const ruleIds = Array.isArray(event.rule_ids)
            ? event.rule_ids
            : event.rule_ids
              ? [event.rule_ids]
              : [];

          return (
            <li
              className={`rounded-lg border p-4 ${
                denied
                  ? "border-red-300 bg-red-50 text-red-950"
                  : "border-slate-200 bg-slate-50 text-slate-800"
              }`}
              key={event.id ?? `${event.order_id ?? "audit"}-${index}`}
            >
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div>
                  <p className="font-semibold">
                    {denied
                      ? "უარყოფილია (DENY)"
                      : event.title ??
                        event.label ??
                        EVENT_LABELS[event.event_type ?? event.type] ??
                        "აუდიტის ჩანაწერი"}
                  </p>
                  {event.order_id && (
                    <p className="mt-1 text-sm">შეკვეთა: {event.order_id}</p>
                  )}
                  {event.actor && (
                    <p className="text-sm">მოქმედი პირი: {event.actor}</p>
                  )}
                </div>
                {(event.timestamp ?? event.created_at ?? event.time) && (
                  <time className="text-xs opacity-75">
                    {displayTime(event.timestamp ?? event.created_at ?? event.time)}
                  </time>
                )}
              </div>

              {event.message && <p className="mt-2 text-sm">{event.message}</p>}

              {denied && (
                <div className="mt-3 space-y-2 text-sm">
                  {ruleIds.length > 0 && (
                    <p>
                      <span className="font-semibold">წესების ID:</span>{" "}
                      {ruleIds.join(", ")}
                    </p>
                  )}
                  {reasons.length > 0 && (
                    <div>
                      <p className="font-semibold">მიზეზები:</p>
                      <ul className="ml-5 list-disc">
                        {reasons.map((reason, reasonIndex) => (
                          <li key={`${reason}-${reasonIndex}`}>{String(reason)}</li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              )}
            </li>
          );
        })}
      </ul>

      <button
        className="mt-5 rounded-lg bg-red-700 px-4 py-2 text-sm font-semibold text-white hover:bg-red-800 disabled:cursor-not-allowed disabled:opacity-60"
        disabled={tampering}
        onClick={tamperAudit}
        type="button"
      >
        ტესტი: ლოგის გაყალბება
      </button>
    </section>
  );
}
