import { useState } from "react";
import AuditPanel from "./components/AuditPanel.jsx";
import OrderTimeline from "./components/OrderTimeline.jsx";

const ORDER_TIMESTAMPS = {
  DRAFT: "2026-12-05T14:55:44Z",
  PAYMENT_LOCKED: "2026-12-05T14:55:46Z",
  RELEASED: "2026-12-05T14:55:49Z",
};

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

export default function App() {
  const [activeOrder, setActiveOrder] = useState({
    ...SAMPLE_ORDER,
    state: "PAYMENT_LOCKED",
    timestamps: ORDER_TIMESTAMPS,
  });
  const [refreshAuditKey, setRefreshAuditKey] = useState(0);
  const selectedOrder = activeOrder;

  const updateOrderState = (state) => {
    setActiveOrder((currentOrder) => ({
      ...currentOrder,
      state,
      timestamps: {
        ...currentOrder.timestamps,
        [state]: new Date().toISOString(),
      },
    }));
    setRefreshAuditKey((key) => key + 1);
  };

  return (
    <main className="min-h-screen bg-slate-50 px-4 py-8 text-slate-900 sm:px-6 lg:px-8">
      <div className="mx-auto max-w-7xl">
        <header className="mb-6">
          <p className="text-sm font-semibold uppercase tracking-wide text-blue-700">
            TrustCart · Devnet
          </p>
          <h1 className="mt-1 text-3xl font-bold tracking-tight">
            შეკვეთის მონიტორინგი
          </h1>
          <p className="mt-2 text-slate-600">
            რეალური Devnet ტრანზაქციები და აუდიტის დემო.
          </p>
        </header>

        <div className="mb-6 flex flex-wrap gap-2">
          {ORDER_STATES.map((item) => (
            <button
              className={`rounded-lg px-4 py-2 text-sm font-semibold transition ${
                activeOrder.state === item.state
                  ? "bg-blue-700 text-white"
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

        <div className="grid grid-cols-1 items-start gap-6 lg:grid-cols-2">
          <OrderTimeline order={selectedOrder} />
          <AuditPanel refreshKey={refreshAuditKey} />
        </div>
      </div>
    </main>
  );
}
