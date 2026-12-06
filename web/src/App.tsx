import {
  useEffect,
  useRef,
  useState,
  type Dispatch,
  type SetStateAction,
} from "react";
import ApprovalPanel from "./components/agent/ApprovalPanel";
import ChatPanel, { describeAgentStep } from "./components/agent/ChatPanel";
import ComparisonTable from "./components/agent/ComparisonTable";
import DeliveryCheckForm from "./components/agent/DeliveryCheckForm";
import DemoMonitoring from "./components/demo/DemoMonitoring";
import ScenarioRunner from "./components/demo/ScenarioRunner";
import {
  agentEndpoint,
  streamPost,
  submitApprovalDecision,
} from "./components/agent/agentApi";
import type {
  AgentStep,
  ApprovalDecision,
  ApprovalEvent,
  ChatMessage,
  ProductComparison,
  RequirementsSnapshot,
  SelectedOrder,
  SseEvent,
} from "./components/agent/types";

const initialMessage: ChatMessage = {
  id: "welcome",
  role: "assistant",
  content: "გამარჯობა! მომწერე, რას ეძებ და რა მოთხოვნებია შენთვის მნიშვნელოვანი.",
};

const PURCHASE_SELECTION_IDLE_TIMEOUT_MS = 35_000;

export default function App() {
  const [messages, setMessages] = useState<ChatMessage[]>([initialMessage]);
  const [steps, setSteps] = useState<AgentStep[]>([]);
  const [comparisons, setComparisons] = useState<ProductComparison[]>([]);
  const [approval, setApproval] = useState<ApprovalEvent | null>(null);
  const [requirements, setRequirements] = useState<RequirementsSnapshot | null>(null);
  const [activeOrderId, setActiveOrderId] = useState<string | null>(null);
  const [selectedOrder, setSelectedOrder] = useState<SelectedOrder | null>(null);
  const [refreshAuditKey, setRefreshAuditKey] = useState(0);
  const [mandateId, setMandateId] = useState("");
  const [busy, setBusy] = useState(false);
  const [selectionContext, setSelectionContext] = useState<{
    message: string;
    mandateId: string | null;
  } | null>(null);
  const [buyingProductKey, setBuyingProductKey] = useState<string | null>(null);
  const [purchaseSelectionStatus, setPurchaseSelectionStatus] = useState("");
  const [purchaseSelectionError, setPurchaseSelectionError] = useState("");
  const purchaseSelectionAbortRef = useRef<AbortController | null>(null);

  useEffect(
    () => () => {
      const controller = purchaseSelectionAbortRef.current;
      purchaseSelectionAbortRef.current = null;
      controller?.abort();
    },
    [],
  );

  const cancelPurchaseSelection = () => {
    const controller = purchaseSelectionAbortRef.current;
    purchaseSelectionAbortRef.current = null;
    controller?.abort();
    setBuyingProductKey(null);
  };

  const sendMessage = async (message: string) => {
    cancelPurchaseSelection();
    const userId = createId();
    const assistantId = createId();
    const activeMandateId = mandateId.trim() || null;
    setMessages((current) => [
      ...current,
      { id: userId, role: "user", content: message },
      { id: assistantId, role: "assistant", content: "" },
    ]);
    setSteps([]);
    setComparisons([]);
    setApproval(null);
    setRequirements(null);
    setActiveOrderId(null);
    setSelectedOrder(null);
    setSelectionContext({ message, mandateId: activeMandateId });
    setPurchaseSelectionError("");
    setPurchaseSelectionStatus("");
    setBusy(true);

    try {
      await streamPost(
        agentEndpoint("/chat"),
        { message, mandate_id: activeMandateId },
        (event) => {
          handleChatEvent(
            event,
            assistantId,
            setMessages,
            setSteps,
            setComparisons,
            setApproval,
            setRequirements,
            setActiveOrderId,
            setSelectedOrder,
          );
        },
      );
    } catch (error) {
      const content =
        error instanceof Error ? error.message : "მოთხოვნის გაგზავნა ვერ მოხერხდა.";
      setMessages((current) =>
        current.map((item) =>
          item.id === assistantId
            ? { ...item, content: `შეცდომა: ${content}` }
            : item,
        ),
      );
    } finally {
      setBusy(false);
    }
  };

  const onApprovalDecision = async (
    decision: ApprovalDecision,
    currentApproval: ApprovalEvent,
    reason?: string,
  ) => {
    try {
      await submitApprovalDecision(currentApproval, decision, reason);
    } finally {
      setRefreshAuditKey((current) => current + 1);
    }
  };

  const onBuyProduct = async (product: ProductComparison) => {
    if (!selectionContext?.mandateId) {
      setPurchaseSelectionStatus("");
      setPurchaseSelectionError(
        "შესყიდვისთვის Control-ში რეგისტრირებული mandate_id არის საჭირო.",
      );
      return;
    }
    if (!product.product_id || !product.merchant_id) {
      setPurchaseSelectionStatus("");
      setPurchaseSelectionError("არჩეული პროდუქტის იდენტიფიკატორი აკლია.");
      return;
    }

    const productKey = comparisonProductKey(product);
    cancelPurchaseSelection();
    const controller = new AbortController();
    purchaseSelectionAbortRef.current = controller;
    let timedOut = false;
    let receivedDone = false;
    let receivedOutcome = false;
    let streamErrorMessage = "";
    const expireIdleStream = () => {
      timedOut = true;
      controller.abort();
    };
    let timeoutId = window.setTimeout(
      expireIdleStream,
      PURCHASE_SELECTION_IDLE_TIMEOUT_MS,
    );
    const resetIdleTimeout = () => {
      window.clearTimeout(timeoutId);
      timeoutId = window.setTimeout(
        expireIdleStream,
        PURCHASE_SELECTION_IDLE_TIMEOUT_MS,
      );
    };
    setBuyingProductKey(productKey);
    setPurchaseSelectionStatus("არჩეული პროდუქტის მონაცემები მოწმდება.");
    setPurchaseSelectionError("");
    try {
      await streamPost(
        agentEndpoint("/purchase-selection"),
        {
          message: selectionContext.message,
          mandate_id: selectionContext.mandateId,
          product_id: product.product_id,
          merchant_id: product.merchant_id,
        },
        (event) => {
          if (
            purchaseSelectionAbortRef.current !== controller ||
            controller.signal.aborted
          ) {
            return;
          }
          resetIdleTimeout();
          if (event.event === "done") {
            receivedDone = true;
            return;
          }
          if (event.event === "step") {
            setPurchaseSelectionStatus(
              purchaseStepSummary(
                optionalString(event.data.step),
                optionalString(event.data.tool),
              ),
            );
          }
          if (event.event === "requirements") {
            setRequirements(asRequirementsSnapshot(event.data.requirements));
          }
          if (event.event === "comparison_table") {
            const refreshed = asProductComparisons(event.data.comparison_table);
            setComparisons((current) =>
              mergeProductComparisons(current, refreshed),
            );
          }
          if (event.event === "error") {
            receivedOutcome = true;
            streamErrorMessage =
              optionalString(event.data.message) ??
              "არჩეული პროდუქტის შესყიდვის მოთხოვნა ვერ შესრულდა.";
            setPurchaseSelectionError(streamErrorMessage);
            setPurchaseSelectionStatus("");
            controller.abort();
          }
          if (event.event === "approval") {
            receivedOutcome = true;
            const approvalId = optionalString(event.data.approval_id);
            const orderId =
              optionalString(event.data.order_id) ?? approvalId;
            const selectedProduct = isRecord(event.data.selected_product)
              ? event.data.selected_product
              : null;
            setApproval({
              approval_id: approvalId,
              request_id: optionalString(event.data.request_id),
              order_id: orderId,
              status:
                optionalString(event.data.status) ?? "pending_approval",
            });
            setActiveOrderId(orderId);
            setSelectedOrder(
              selectedProduct
                ? { order_id: orderId, product: selectedProduct }
                : {
                    order_id: orderId,
                    product: {
                      product_id: product.product_id,
                      merchant_id: product.merchant_id,
                      title: product.title,
                      price_gel: product.price_gel,
                    },
                  },
            );
            setPurchaseSelectionStatus(
              "არჩეული პროდუქტის მოთხოვნა Control-ს გადაეცა.",
            );
          }
        },
        controller.signal,
      );
      if (purchaseSelectionAbortRef.current !== controller) return;
      if (!receivedDone) {
        throw new Error(
          streamErrorMessage ||
            "აგენტის ნაკადი პასუხის დასრულების სიგნალის გარეშე შეწყდა.",
        );
      }
      if (!receivedOutcome) {
        throw new Error("შესყიდვის მოთხოვნის შედეგი სერვერს არ დაუბრუნებია.");
      }
    } catch (error) {
      if (purchaseSelectionAbortRef.current !== controller) return;
      const message = streamErrorMessage || (timedOut
        ? "აგენტისგან პასუხი დროულად არ მოვიდა. სტატუსის გადამოწმებამდე თავიდან ნუ გაგზავნი."
        : error instanceof Error && error.name === "AbortError"
          ? "შესყიდვის მოთხოვნა შეწყდა."
          : error instanceof Error
            ? error.message
            : "არჩეული პროდუქტის მოთხოვნა ვერ გაიგზავნა.");
      setPurchaseSelectionError(message);
      setPurchaseSelectionStatus("");
    } finally {
      window.clearTimeout(timeoutId);
      if (purchaseSelectionAbortRef.current === controller) {
        purchaseSelectionAbortRef.current = null;
        setBuyingProductKey(null);
        setRefreshAuditKey((current) => current + 1);
      }
    }
  };

  const purchaseDisabledReason = !selectionContext?.mandateId
    ? "mandate_id საჭიროა"
    : approval
      ? "მოთხოვნა უკვე გაიგზავნა"
      : buyingProductKey
        ? "მოთხოვნა მუშავდება"
        : null;

  return (
    <main className="mx-auto min-h-screen max-w-7xl px-4 py-6 sm:px-6 lg:px-8">
      <header className="mb-7 flex flex-wrap items-center justify-between gap-4">
        <div>
          <p className="text-xs font-bold uppercase tracking-[0.2em] text-indigo-600">
            Trustcart
          </p>
          <h1 className="mt-1 text-2xl font-black tracking-tight text-slate-900 sm:text-3xl">
            სანდო შესყიდვები, შენს კონტროლში
          </h1>
        </div>
        <span className="rounded-full border border-emerald-200 bg-emerald-50 px-3 py-1.5 text-xs font-semibold text-emerald-800">
          გადაწყვეტილება შენთანაა
        </span>
      </header>

      <div className="mb-6">
        <ScenarioRunner
          onComparison={(value) => setComparisons(asProductComparisons(value))}
          onSelectionContext={(message, nextMandateId) => {
            cancelPurchaseSelection();
            setSelectionContext({ message, mandateId: nextMandateId });
            setPurchaseSelectionError("");
            setPurchaseSelectionStatus("");
          }}
          onApproval={(nextApproval, product) => {
            const orderId = nextApproval.order_id ?? nextApproval.approval_id;
            setApproval(nextApproval);
            setActiveOrderId(orderId);
            setSelectedOrder(
              product ? { order_id: orderId, product } : null,
            );
            setRefreshAuditKey((current) => current + 1);
          }}
          onRequirements={(value) =>
            setRequirements(asRequirementsSnapshot(value))
          }
          onScenarioReset={() => {
            cancelPurchaseSelection();
            setApproval(null);
            setRequirements(null);
            setActiveOrderId(null);
            setSelectedOrder(null);
            setSelectionContext(null);
            setPurchaseSelectionStatus("");
            setPurchaseSelectionError("");
          }}
        />
      </div>

      <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1.05fr)_minmax(0,0.95fr)]">
        <div className="space-y-6">
          <details className="rounded-2xl border border-slate-200 bg-white px-4 py-3 shadow-sm">
            <summary className="cursor-pointer text-sm font-semibold text-slate-700">
              ჩატი აგენტთან — ალტერნატიული რეჟიმი
            </summary>
            <div className="mt-4">
              <ChatPanel
                messages={messages}
                steps={steps}
                busy={busy}
                mandateId={mandateId}
                onMandateIdChange={setMandateId}
                onSend={(message) => void sendMessage(message)}
              />
            </div>
          </details>
          <ComparisonTable
            products={comparisons}
            onBuyProduct={(product) => void onBuyProduct(product)}
            buyingProductKey={buyingProductKey}
            purchaseDisabled={Boolean(purchaseDisabledReason)}
            purchaseDisabledReason={purchaseDisabledReason}
            purchaseStatus={purchaseSelectionStatus}
            purchaseError={purchaseSelectionError}
          />
          {approval && (
            <ApprovalPanel
              approval={approval}
              onApprovalDecision={onApprovalDecision}
            />
          )}
          <DeliveryCheckForm
            activeOrderId={activeOrderId}
            requirements={requirements}
            selectedOrder={selectedOrder}
            onDeliveryVerdict={() =>
              setRefreshAuditKey((current) => current + 1)
            }
          />
        </div>

        <div
          className="space-y-6"
          data-refresh-audit-key={refreshAuditKey}
        >
          {activeOrderId && (
            <section className="rounded-2xl border border-indigo-200 bg-indigo-50 p-4">
              <h2 className="font-bold text-indigo-950">ცოცხალი სცენარის შეკვეთა</h2>
              <p className="mt-1 break-all text-sm text-indigo-800">
                Order ID: {activeOrderId}
              </p>
              <p className="mt-1 text-xs text-indigo-700">
                მიმდინარე შეკვეთის სტატუსი Control-იდან იტვირთება.
              </p>
            </section>
          )}
          <DemoMonitoring
            refreshKey={refreshAuditKey}
            activeOrderId={activeOrderId}
            onAuditRefresh={() =>
              setRefreshAuditKey((current) => current + 1)
            }
          />
        </div>
      </div>

      <footer className="mt-8 border-t border-slate-200 py-5 text-center text-xs text-slate-500">
        გადაწყვეტილების მიღებამდე გადაამოწმე მოთხოვნებისა და პროდუქტის მონაცემების შესაბამისობა.
      </footer>
    </main>
  );
}

function handleChatEvent(
  event: SseEvent,
  assistantId: string,
  setMessages: Dispatch<SetStateAction<ChatMessage[]>>,
  setSteps: Dispatch<SetStateAction<AgentStep[]>>,
  setComparisons: Dispatch<SetStateAction<ProductComparison[]>>,
  setApproval: Dispatch<SetStateAction<ApprovalEvent | null>>,
  setRequirements: Dispatch<SetStateAction<RequirementsSnapshot | null>>,
  setActiveOrderId: Dispatch<SetStateAction<string | null>>,
  setSelectedOrder: Dispatch<SetStateAction<SelectedOrder | null>>,
) {
  if (event.event === "requirements") {
    setRequirements(asRequirementsSnapshot(event.data.requirements));
  }
  if (event.event === "step") {
    setSteps((current) => [
      ...current,
      {
        id: createId(),
        label: describeAgentStep(event.data.step, event.data.tool),
      },
    ]);
  }
  if (event.event === "comparison_table") {
    const rows = asProductComparisons(event.data.comparison_table);
    setComparisons(rows);
  }
  if (event.event === "approval") {
    const approvalId = optionalString(event.data.approval_id);
    const orderId = optionalString(event.data.order_id) ?? approvalId;
    const selectedProduct = isRecord(event.data.selected_product)
      ? event.data.selected_product
      : null;
    setActiveOrderId(orderId);
    setSelectedOrder(
      selectedProduct ? { order_id: orderId, product: selectedProduct } : null,
    );
    setApproval({
      approval_id: approvalId,
      request_id: optionalString(event.data.request_id),
      order_id: orderId,
      status: typeof event.data.status === "string" ? event.data.status : "pending_approval",
    });
  }
  if (event.event === "final") {
    const reasoning =
      typeof event.data.reasoning === "string"
        ? event.data.reasoning
        : "შედეგების დამუშავება დასრულდა.";
    setMessages((current) =>
      current.map((item) =>
        item.id === assistantId ? { ...item, content: reasoning } : item,
      ),
    );
    if (Array.isArray(event.data.comparison_table)) {
      setComparisons(asProductComparisons(event.data.comparison_table));
    }
  }
  if (event.event === "error") {
    setMessages((current) =>
      current.map((item) =>
        item.id === assistantId
          ? { ...item, content: "აგენტმა მოთხოვნის დამუშავება ვერ შეძლო. სცადე მოგვიანებით." }
          : item,
      ),
    );
  }
}

function asProductComparisons(value: unknown): ProductComparison[] {
  if (!Array.isArray(value)) return [];
  return value.filter(isProductComparison);
}

function isProductComparison(value: unknown): value is ProductComparison {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return false;
  const product = value as Record<string, unknown>;
  return (
    typeof product.title === "string" &&
    isNullableString(product.product_id) &&
    isNullableString(product.merchant_id) &&
    (product.price_gel === undefined ||
      product.price_gel === null ||
      typeof product.price_gel === "string" ||
      typeof product.price_gel === "number") &&
    (typeof product.available === "boolean" || product.available === null) &&
    Array.isArray(product.must_have) &&
    product.must_have.every(isRequirementComparison)
  );
}

function mergeProductComparisons(
  current: ProductComparison[],
  refreshed: ProductComparison[],
): ProductComparison[] {
  const merged = new Map(
    current.map((product) => [comparisonProductKey(product), product]),
  );
  for (const product of refreshed) {
    merged.set(comparisonProductKey(product), product);
  }
  return [...merged.values()];
}

function comparisonProductKey(product: ProductComparison): string {
  return `${product.merchant_id ?? ""}:${product.product_id ?? product.title}`;
}

function purchaseStepSummary(step: string | null, tool: string | null): string {
  if (step === "tool_call") {
    if (tool === "get_product") return "არჩეული პროდუქტის მონაცემები იტვირთება.";
    if (tool === "get_quote") return "შეთავაზების მონაცემები იტვირთება.";
    if (tool === "request_purchase") {
      return "Control-ში შესყიდვის მოთხოვნა იგზავნება.";
    }
  }
  if (step === "tool_result") {
    if (tool === "get_product") return "არჩეული პროდუქტის მონაცემები მიღებულია.";
    if (tool === "get_quote") return "შეთავაზების მონაცემები მიღებულია.";
    if (tool === "request_purchase") return "Control-ის პასუხი მიღებულია.";
  }
  const labels: Record<string, string> = {
    accepted: "არჩევანი მიღებულია.",
    normalizing_requirements: "მოთხოვნები ხელახლა მოწმდება.",
    generating: "აგენტის პასუხი მუშავდება.",
  };
  return step ? labels[step] ?? "შესყიდვის მოთხოვნა მუშავდება." : "შესყიდვის მოთხოვნა მუშავდება.";
}

function isRequirementComparison(value: unknown): value is ProductComparison["must_have"][number] {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return false;
  const rule = value as Record<string, unknown>;
  return (
    typeof rule.key === "string" &&
    typeof rule.label_ge === "string" &&
    typeof rule.op === "string" &&
    ["match", "mismatch", "contradiction", "unverified"].includes(String(rule.outcome)) &&
    typeof rule.outcome_ge === "string" &&
    typeof rule.explanation_ge === "string"
  );
}

function isNullableString(value: unknown): value is string | null {
  return typeof value === "string" || value === null;
}

function optionalString(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

function asRequirementsSnapshot(value: unknown): RequirementsSnapshot | null {
  if (!isRecord(value) || typeof value.category !== "string") return null;
  if (
    !Array.isArray(value.must_have) ||
    !value.must_have.every(isRequirementRule)
  ) {
    return null;
  }
  if (
    !Array.isArray(value.nice_to_have) ||
    !value.nice_to_have.every(isRequirementRule)
  ) {
    return null;
  }
  if (value.budget_gel !== null && typeof value.budget_gel !== "number") return null;
  if (value.deliver_by !== null && typeof value.deliver_by !== "string") return null;
  if (value.city !== null && typeof value.city !== "string") return null;
  return {
    category: value.category,
    must_have: value.must_have,
    nice_to_have: value.nice_to_have,
    budget_gel: value.budget_gel,
    deliver_by: value.deliver_by,
    city: value.city,
  };
}

function isRequirementRule(
  value: unknown,
): value is RequirementsSnapshot["must_have"][number] {
  if (!isRecord(value)) return false;
  return (
    typeof value.key === "string" &&
    typeof value.op === "string" &&
    "value" in value
  );
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function createId(): string {
  return `${Date.now()}-${Math.random().toString(36).slice(2)}`;
}
