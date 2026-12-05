import { useState, type Dispatch, type SetStateAction } from "react";
import ApprovalPanel from "./components/agent/ApprovalPanel";
import ChatPanel, { describeAgentStep } from "./components/agent/ChatPanel";
import ComparisonTable from "./components/agent/ComparisonTable";
import DeliveryCheckForm from "./components/agent/DeliveryCheckForm";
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

  const sendMessage = async (message: string) => {
    const userId = createId();
    const assistantId = createId();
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
    setBusy(true);

    try {
      await streamPost(
        agentEndpoint("/chat"),
        { message, mandate_id: mandateId.trim() || null },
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
    await submitApprovalDecision(currentApproval, decision, reason);
    setRefreshAuditKey((current) => current + 1);
  };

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

      <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1.05fr)_minmax(0,0.95fr)]">
        <div className="space-y-6">
          <ChatPanel
            messages={messages}
            steps={steps}
            busy={busy}
            mandateId={mandateId}
            onMandateIdChange={setMandateId}
            onSend={(message) => void sendMessage(message)}
          />
          <ComparisonTable products={comparisons} />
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
          <section
            className="min-h-64 rounded-3xl border border-dashed border-slate-300 bg-slate-50 p-6"
            data-integration-slot="OrderTimeline"
          >
            <h2 className="text-lg font-bold text-slate-900">შეკვეთის ისტორია</h2>
            <p className="mt-2 text-sm leading-6 text-slate-500">
              OrderTimeline კომპონენტის ინტეგრაციის ადგილი.
            </p>
            {activeOrderId && (
              <p className="mt-4 break-all text-xs text-slate-500">
                აქტიური შეკვეთა: {activeOrderId}
              </p>
            )}
          </section>
          <section
            className="min-h-64 rounded-3xl border border-dashed border-slate-300 bg-slate-50 p-6"
            data-integration-slot="AuditPanel"
          >
            <h2 className="text-lg font-bold text-slate-900">აუდიტის ჩანაწერები</h2>
            <p className="mt-2 text-sm leading-6 text-slate-500">
              AuditPanel კომპონენტის ინტეგრაციის ადგილი.
            </p>
          </section>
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
    (typeof product.available === "boolean" || product.available === null) &&
    Array.isArray(product.must_have) &&
    product.must_have.every(isRequirementComparison)
  );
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
