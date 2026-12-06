import { useEffect, useState, type SyntheticEvent } from "react";
import AuditPanel from "../AuditPanel.jsx";
import OrderTimeline from "../OrderTimeline.jsx";
import { controlEndpoint } from "../agent/agentApi";
import LiveAuditPanel from "./LiveAuditPanel";

const SAMPLE_ORDER = {
  order_id: "live-rel-1796482544",
  amount_gel: 2,
  lock_sig:
    "4RWMNFPuNg91KKzyeiVsSEGgudAPqHHqJoQc3FvUMCyy7iMZdBvJypzUbadJhUuy3LfiEDjFvspCiLS8BmD4oS3o",
  release_sig:
    "4Dkp3jTuuPFVG1zuevQZdgXXSjMFGXWk2stZfFoiPLqcy1sScyx3khrN8QFqQsmjvKF3ktq769JemVhQGiupFcWb",
};

const ORDER_STATES = [
  { state: "PAYMENT_LOCKED", label: "თანხა დაბლოკილია" },
  { state: "RELEASED", label: "გადახდილია" },
  { state: "REFUNDED", label: "თანხა დაბრუნებულია" },
];

const INITIAL_TIMESTAMPS = {
  DRAFT: "2026-12-05T14:55:44Z",
  PAYMENT_LOCKED: "2026-12-05T14:55:46Z",
  RELEASED: "2026-12-05T14:55:49Z",
};

interface SampleOrderState {
  state: string;
  timestamps: Record<string, string>;
}

interface DemoMonitoringProps {
  refreshKey: number;
  activeOrderId: string | null;
  onAuditRefresh: () => void;
}

interface LiveOrder {
  order_id: string;
  state: string;
  price_gel: number | string;
  deliver_by?: string | null;
  escrow_ref?: string | null;
  lock_signature?: string | null;
  lock_explorer_url?: string | null;
  release_signature?: string | null;
  release_explorer_url?: string | null;
  released_at?: string | null;
  refund_signature?: string | null;
  refund_explorer_url?: string | null;
  refund_reason?: string | null;
  refunded_at?: string | null;
  delivery_matches_request?: boolean | null;
  delivery_reason?: string | null;
  delivery_checked_at?: string | null;
  merchant_order_id?: string | null;
  created_at?: string;
  updated_at?: string;
  guard_decision?: { decision?: string } | null;
  product?: { title?: string } | null;
}

export default function DemoMonitoring({
  refreshKey,
  activeOrderId,
  onAuditRefresh,
}: DemoMonitoringProps) {
  const [activeOrder, setActiveOrder] = useState<SampleOrderState>({
    state: "PAYMENT_LOCKED",
    timestamps: INITIAL_TIMESTAMPS,
  });
  const [showOrderTimeline, setShowOrderTimeline] = useState(false);
  const [showLiveAudit, setShowLiveAudit] = useState(false);
  const [showLegacyAudit, setShowLegacyAudit] = useState(false);
  const [liveOrder, setLiveOrder] = useState<LiveOrder | null>(null);
  const [liveOrderLoading, setLiveOrderLoading] = useState(false);
  const [liveOrderError, setLiveOrderError] = useState("");
  const [verificationMessages, setVerificationMessages] = useState<
    Record<string, string>
  >({});
  const [verifyingSignature, setVerifyingSignature] = useState("");

  useEffect(() => {
    setShowLiveAudit(activeOrderId !== null);
  }, [activeOrderId]);

  useEffect(() => {
    if (!activeOrderId) {
      setLiveOrder(null);
      setLiveOrderError("");
      setLiveOrderLoading(false);
      return;
    }

    const controller = new AbortController();
    setLiveOrder(null);
    setLiveOrderLoading(true);
    setLiveOrderError("");
    fetch(controlEndpoint(`/orders/${encodeURIComponent(activeOrderId)}`), {
      signal: controller.signal,
    })
      .then(async (response) => {
        if (!response.ok) {
          throw new Error(`შეკვეთის ჩატვირთვა ვერ მოხერხდა (${response.status}).`);
        }
        return (await response.json()) as unknown;
      })
      .then((value) => {
        if (!isLiveOrder(value)) {
          throw new Error("Control-ის შეკვეთის პასუხის ფორმატი არასწორია.");
        }
        setLiveOrder(value);
      })
      .catch((requestError: unknown) => {
        if (controller.signal.aborted) return;
        setLiveOrderError(
          requestError instanceof Error
            ? requestError.message
            : "Control-იდან შეკვეთის ჩატვირთვა ვერ მოხერხდა.",
        );
      })
      .finally(() => {
        if (!controller.signal.aborted) setLiveOrderLoading(false);
      });

    return () => controller.abort();
  }, [activeOrderId, refreshKey]);

  const updateOrderState = (state: string) => {
    setActiveOrder((current) => ({
      state,
      timestamps: { ...current.timestamps, [state]: new Date().toISOString() },
    }));
    onAuditRefresh();
  };

  const verifyPayment = async (signature: string) => {
    setVerifyingSignature(signature);
    setVerificationMessages((current) => ({ ...current, [signature]: "" }));
    try {
      const response = await fetch(
        controlEndpoint(`/payments/verify/${encodeURIComponent(signature)}`),
      );
      if (!response.ok) {
        throw new Error(`Devnet verification failed (${response.status}).`);
      }
      const value: unknown = await response.json();
      const status =
        isRecord(value) && typeof value.confirmation_status === "string"
          ? value.confirmation_status
          : "confirmed";
      setVerificationMessages((current) => ({
        ...current,
        [signature]: `Verified on Devnet · ${status}`,
      }));
    } catch (requestError: unknown) {
      setVerificationMessages((current) => ({
        ...current,
        [signature]:
          requestError instanceof Error
            ? requestError.message
            : "Devnet verification failed.",
      }));
    } finally {
      setVerifyingSignature("");
    }
  };

  return (
    <div className="space-y-3">
      <section className="rounded-3xl border border-slate-200 bg-white p-4 shadow-sm">
        <header className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <p className="text-xs font-bold uppercase tracking-wide text-indigo-600">
              Escrow / Solana Monitoring
            </p>
            <h2 className="mt-1 text-lg font-bold text-slate-900">შეკვეთის მონიტორინგი</h2>
          </div>
        </header>
        {activeOrderId ? (
          <div className="rounded-xl border border-indigo-100 bg-indigo-50/60 p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="rounded-full bg-emerald-100 px-2.5 py-1 text-[11px] font-bold text-emerald-800">
                LIVE · Control
              </span>
              {liveOrder && (
                <span className={`rounded-full px-2.5 py-1 text-xs font-bold ${orderStateStyle(liveOrder.state)}`}>
                  {orderStateLabel(liveOrder.state)}
                </span>
              )}
            </div>
            <p className="mt-2 break-all text-xs text-slate-600">
              Order ID: {activeOrderId}
            </p>
            {liveOrderLoading && (
              <p className="mt-2 text-sm text-slate-500">Control-ის შეკვეთა იტვირთება...</p>
            )}
            {liveOrderError && (
              <p role="alert" className="mt-2 text-sm text-rose-700">{liveOrderError}</p>
            )}
            {liveOrder && (
              <dl className="mt-3 grid gap-2 text-sm sm:grid-cols-2">
                {liveOrder.product?.title && (
                  <div>
                    <dt className="text-xs text-slate-500">პროდუქტი</dt>
                    <dd className="font-semibold text-slate-800">{liveOrder.product.title}</dd>
                  </div>
                )}
                <div>
                  <dt className="text-xs text-slate-500">თანხა</dt>
                  <dd className="font-semibold text-slate-800">{liveOrder.price_gel} GEL</dd>
                </div>
                {liveOrder.deliver_by && (
                  <div>
                    <dt className="text-xs text-slate-500">მიწოდების ვადა</dt>
                    <dd className="font-semibold text-slate-800">{liveOrder.deliver_by}</dd>
                  </div>
                )}
                <div>
                  <dt className="text-xs text-slate-500">Guard</dt>
                  <dd className="font-semibold text-slate-800">
                    {liveOrder.guard_decision?.decision ?? "განახლდა"}
                  </dd>
                </div>
                <div>
                  <dt className="text-xs text-slate-500">Escrow reference</dt>
                  <dd className="break-all font-mono text-xs text-slate-700">
                    {liveOrder.escrow_ref ?? "ესქრო ჯერ არ არის შექმნილი."}
                  </dd>
                  {liveOrder.escrow_ref && (
                    <a
                      className="mt-1 inline-block text-xs font-semibold text-indigo-700 underline"
                      href={`https://explorer.solana.com/tx/${encodeURIComponent(liveOrder.escrow_ref)}?cluster=devnet`}
                      target="_blank"
                      rel="noreferrer"
                    >
                      Solana Explorer-ზე ნახვა ↗
                    </a>
                  )}
                </div>
                {liveOrder.merchant_order_id && (
                  <div>
                    <dt className="text-xs text-slate-500">Merchant order</dt>
                    <dd className="break-all text-xs text-slate-700">
                      {liveOrder.merchant_order_id}
                    </dd>
                  </div>
                )}
                {liveOrder.delivery_matches_request !== undefined &&
                  liveOrder.delivery_matches_request !== null && (
                    <div>
                      <dt className="text-xs text-slate-500">მიწოდების შემოწმება</dt>
                      <dd className="font-semibold text-slate-800">
                        {liveOrder.delivery_matches_request ? "ემთხვევა მოთხოვნას" : "უარყოფილია"}
                      </dd>
                      {liveOrder.delivery_reason && (
                        <dd className="mt-1 text-xs text-slate-600">{liveOrder.delivery_reason}</dd>
                      )}
                    </div>
                  )}
                {liveOrder.refund_reason && (
                  <div>
                    <dt className="text-xs text-slate-500">Refund reason</dt>
                    <dd className="text-sm text-slate-800">{liveOrder.refund_reason}</dd>
                  </div>
                )}
                <div className="space-y-2 sm:col-span-2">
                  {[
                    {
                      label: "Escrow lock",
                      signature: liveOrder.lock_signature ?? liveOrder.escrow_ref,
                      explorerUrl: liveOrder.lock_explorer_url,
                    },
                    {
                      label: "Merchant release",
                      signature: liveOrder.release_signature,
                      explorerUrl: liveOrder.release_explorer_url,
                    },
                    {
                      label: "Buyer refund",
                      signature: liveOrder.refund_signature,
                      explorerUrl: liveOrder.refund_explorer_url,
                    },
                  ]
                    .filter(
                      (transaction): transaction is typeof transaction & { signature: string } =>
                        typeof transaction.signature === "string" &&
                        transaction.signature.length > 0,
                    )
                    .map((transaction) => (
                      <div
                        key={transaction.label}
                        className="rounded-lg border border-slate-200 bg-white p-2"
                      >
                        <p className="text-xs font-semibold text-slate-700">
                          {transaction.label}
                        </p>
                        <code className="mt-1 block break-all text-[11px] text-slate-600">
                          {transaction.signature}
                        </code>
                        <div className="mt-1 flex flex-wrap items-center gap-3">
                          <a
                            className="text-xs font-semibold text-indigo-700 underline"
                            href={
                              transaction.explorerUrl ??
                              `https://explorer.solana.com/tx/${encodeURIComponent(transaction.signature)}?cluster=devnet`
                            }
                            target="_blank"
                            rel="noreferrer"
                          >
                            Solana Explorer ↗
                          </a>
                          <button
                            className="text-xs font-semibold text-indigo-700 underline disabled:text-slate-400"
                            disabled={verifyingSignature === transaction.signature}
                            onClick={() => void verifyPayment(transaction.signature)}
                            type="button"
                          >
                            {verifyingSignature === transaction.signature
                              ? "Verifying..."
                              : "Verify on Devnet"}
                          </button>
                        </div>
                        {verificationMessages[transaction.signature] && (
                          <p
                            className={`mt-1 text-xs ${
                              verificationMessages[transaction.signature].startsWith("Verified")
                                ? "text-emerald-700"
                                : "text-rose-700"
                            }`}
                            role="status"
                          >
                            {verificationMessages[transaction.signature]}
                          </p>
                        )}
                      </div>
                    ))}
                </div>
              </dl>
            )}
          </div>
        ) : (
          <>
            <p className="mb-3 text-xs leading-5 text-slate-500">
              Sample შეკვეთა ცოცხალ სცენარს არ უკავშირდება.
            </p>
            <span className="mb-2 inline-flex rounded-full bg-amber-100 px-2.5 py-1 text-[11px] font-bold text-amber-900">
              Sample / ნიმუში
            </span>
            <div className="mb-3 flex flex-wrap gap-2">
              {ORDER_STATES.map((item) => (
                <button
                  className={`rounded-lg px-2.5 py-1.5 text-xs font-semibold transition ${
                    activeOrder.state === item.state
                      ? "bg-indigo-700 text-white"
                      : "border border-slate-300 bg-white text-slate-700 hover:bg-slate-100"
                  }`}
                  key={item.state}
                  onClick={() => updateOrderState(item.state)}
                  type="button"
                >
                  {item.label}
                </button>
              ))}
            </div>
            <details
              className="rounded-xl border border-slate-200 px-3 py-2"
              onToggle={(event: SyntheticEvent<HTMLDetailsElement>) =>
                setShowOrderTimeline(event.currentTarget.open)
              }
            >
              <summary className="cursor-pointer text-sm font-semibold text-slate-700">
                Sample timeline და Solana Explorer ბმულები
              </summary>
              <div className="pt-3">
                {showOrderTimeline && (
                  <OrderTimeline
                    order={{
                      ...SAMPLE_ORDER,
                      state: activeOrder.state,
                      timestamps: activeOrder.timestamps,
                    }}
                  />
                )}
              </div>
            </details>
          </>
        )}
      </section>

      <details
        className="rounded-3xl border border-slate-200 bg-white p-4 shadow-sm"
        open={showLiveAudit}
        onToggle={(event: SyntheticEvent<HTMLDetailsElement>) =>
          setShowLiveAudit(event.currentTarget.open)
        }
      >
        <summary className="cursor-pointer list-none text-sm font-bold text-slate-900">
          <span className="mr-2 inline-flex rounded-full bg-emerald-100 px-2.5 py-1 text-[11px] font-bold text-emerald-800">
            LIVE
          </span>
          Live Audit Log · Control API
        </summary>
        <div className="mt-3">
          {showLiveAudit && <LiveAuditPanel refreshKey={refreshKey} />}
          <details
            className="mt-3 border-t border-slate-200 pt-3"
            onToggle={(event: SyntheticEvent<HTMLDetailsElement>) =>
              setShowLegacyAudit(event.currentTarget.open)
            }
          >
            <summary className="cursor-pointer text-xs font-semibold text-slate-600">
              ძველი AuditPanel sample / mock დემო
            </summary>
            <p className="my-3 text-xs leading-5 text-amber-800">
              ეს დამატებითი ნიმუში მონაცემებსა და demo ღილაკებს იყენებს; ცოცხალი
              audit ზემოთ, Control API-დან იტვირთება.
            </p>
            {showLegacyAudit && <AuditPanel refreshKey={refreshKey} />}
          </details>
        </div>
      </details>
    </div>
  );
}

function isLiveOrder(value: unknown): value is LiveOrder {
  if (!isRecord(value)) return false;
  if (
    [
      "escrow_ref",
      "lock_signature",
      "lock_explorer_url",
      "release_signature",
      "release_explorer_url",
      "released_at",
      "refund_signature",
      "refund_explorer_url",
      "refund_reason",
      "refunded_at",
      "deliver_by",
      "delivery_reason",
      "delivery_checked_at",
      "merchant_order_id",
      "created_at",
      "updated_at",
    ].some(
      (field) =>
        value[field] !== undefined &&
        value[field] !== null &&
        typeof value[field] !== "string",
    )
  ) {
    return false;
  }
  if (
    value.delivery_matches_request !== undefined &&
    value.delivery_matches_request !== null &&
    typeof value.delivery_matches_request !== "boolean"
  ) {
    return false;
  }
  if (
    value.product !== undefined &&
    value.product !== null &&
    (!isRecord(value.product) ||
      (value.product.title !== undefined && typeof value.product.title !== "string"))
  ) {
    return false;
  }
  if (
    value.guard_decision !== undefined &&
    value.guard_decision !== null &&
    (!isRecord(value.guard_decision) ||
      (value.guard_decision.decision !== undefined &&
        typeof value.guard_decision.decision !== "string"))
  ) {
    return false;
  }
  return (
    typeof value.order_id === "string" &&
    typeof value.state === "string" &&
    (typeof value.price_gel === "string" || typeof value.price_gel === "number")
  );
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function orderStateLabel(state: string): string {
  const labels: Record<string, string> = {
    received: "მიღებულია",
    awaiting_human: "ელოდება დადასტურებას",
    approved: "დამტკიცებულია",
    rejected: "უარყოფილია",
    payment_locked: "თანხა დაბლოკილია Escrow-ში",
    payment_failed: "Escrow-ის შეცდომა",
    merchant_order_created: "შეკვეთა მაღაზიაში შეიქმნა",
    merchant_order_failed: "მაღაზიის შეკვეთის შეცდომა",
    shipped: "გამოგზავნილია",
    delivered: "მიწოდებულია",
    delivery_verified: "მიწოდება დადასტურებულია",
    delivery_disputed: "მიწოდება სადავოა",
    refunded: "თანხა დაბრუნებულია",
  };
  return labels[state.toLowerCase()] ?? "სტატუსი განახლდა";
}

function orderStateStyle(state: string): string {
  if (["payment_locked", "merchant_order_created", "delivered", "delivery_verified"].includes(state)) {
    return "bg-emerald-100 text-emerald-800";
  }
  if (["rejected", "payment_failed", "merchant_order_failed", "delivery_disputed", "refunded"].includes(state)) {
    return "bg-rose-100 text-rose-800";
  }
  return "bg-amber-100 text-amber-800";
}
