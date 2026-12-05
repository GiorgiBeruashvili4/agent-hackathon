import { useEffect, useState } from "react";

const STATE_LABELS = {
  DRAFT: "მონახაზი",
  AWAITING_USER_CONFIRM: "ელოდება მომხმარებლის დასტურს",
  PAYMENT_LOCKED: "თანხა დაბლოკილია Escrow-ში",
  SHIPPED: "გამოგზავნილია",
  DELIVERED: "მიწოდებულია",
  VERIFYING: "მოწმდება",
  RELEASED: "გადახდილია მაღაზიისთვის",
  REFUNDED: "თანხა დაბრუნებულია",
  DISPUTED: "დავაშია",
  REJECTED_BY_GUARD: "უარყოფილია Guard-ის მიერ",
  EXPIRED: "ვადაგასულია",
  PAYMENT_FAILED: "გადახდის შეცდომა",
};

const SIGNATURES = [
  ["lock_sig", "თანხის დაბლოკვა"],
  ["release_sig", "მაღაზიისთვის გადახდა"],
  ["refund_sig", "თანხის დაბრუნება"],
];

function formatTimestamp(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? String(value)
    : date.toLocaleString("ka-GE");
}

export default function OrderTimeline({
  order,
  controlEventsUrl = "http://localhost:8002/events",
}) {
  const [liveState, setLiveState] = useState(order.state);

  useEffect(() => {
    setLiveState(order.state);
  }, [order.order_id, order.state]);

  useEffect(() => {
    if (typeof EventSource === "undefined") return undefined;

    const source = new EventSource(controlEventsUrl);
    source.onmessage = (event) => {
      let update;
      try {
        update = JSON.parse(event.data);
      } catch {
        return;
      }
      if (
        update.order_id === order.order_id &&
        Object.prototype.hasOwnProperty.call(STATE_LABELS, update.state)
      ) {
        setLiveState(update.state);
      }
    };
    source.onerror = () => {};

    return () => source.close();
  }, [controlEventsUrl, order.order_id]);

  const timestamps =
    order.timestamps && typeof order.timestamps === "object"
      ? order.timestamps
      : {};
  const events = Object.entries(timestamps)
    .filter(([state, timestamp]) => STATE_LABELS[state] && timestamp != null)
    .sort((left, right) => new Date(left[1]).getTime() - new Date(right[1]).getTime());
  if (!events.some(([state]) => state === liveState)) {
    events.push([liveState, timestamps[liveState]]);
  }

  return (
    <section
      aria-live="polite"
      className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-sm text-slate-500">შეკვეთა</p>
          <h2 className="font-semibold text-slate-900">{order.order_id}</h2>
        </div>
        <span className="rounded-full bg-blue-50 px-3 py-1 text-sm font-medium text-blue-800">
          {STATE_LABELS[liveState] ?? liveState}
        </span>
      </div>

      <p className="mt-4 text-slate-700">
        თანხა: <span className="font-medium">{order.amount_gel} GEL</span>
      </p>

      <ol className="mt-5 space-y-4 border-l border-slate-200 pl-4">
        {events.map(([state, timestamp], index) => (
          <li className="relative" key={`${state}-${index}`}>
            <span className="absolute -left-[21px] top-1 h-3 w-3 rounded-full bg-blue-500 ring-4 ring-white" />
            <p className="font-medium text-slate-800">
              {STATE_LABELS[state] ?? state}
            </p>
            {timestamp != null && (
              <time className="text-sm text-slate-500">
                {formatTimestamp(timestamp)}
              </time>
            )}
          </li>
        ))}
      </ol>

      {SIGNATURES.some(([field]) => order[field]) && (
        <div className="mt-5 border-t border-slate-100 pt-4">
          <h3 className="mb-2 text-sm font-semibold text-slate-700">
            Solana ტრანზაქციები
          </h3>
          <ul className="space-y-2">
            {SIGNATURES.map(
              ([field, label]) =>
                order[field] && (
                  <li className="text-sm" key={field}>
                    <span className="mr-2 text-slate-600">{label}:</span>
                    <a
                      className="font-medium text-blue-700 underline hover:text-blue-900"
                      href={`https://explorer.solana.com/tx/${order[field]}?cluster=devnet`}
                      target="_blank"
                      rel="noreferrer"
                    >
                      Solana Explorer-ზე ნახვა ↗
                    </a>
                  </li>
                ),
            )}
          </ul>
        </div>
      )}
    </section>
  );
}
