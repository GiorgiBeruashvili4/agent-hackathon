import { useState, type FormEvent } from "react";
import type { AgentStep, ChatMessage } from "./types";

interface ChatPanelProps {
  messages: ChatMessage[];
  steps: AgentStep[];
  busy: boolean;
  mandateId: string;
  onMandateIdChange: (value: string) => void;
  onSend: (message: string) => void;
}

export default function ChatPanel({
  messages,
  steps,
  busy,
  mandateId,
  onMandateIdChange,
  onSend,
}: ChatPanelProps) {
  const [draft, setDraft] = useState("");

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const message = draft.trim();
    if (!message || busy) return;
    setDraft("");
    onSend(message);
  };

  return (
    <section className="flex min-h-[34rem] flex-col rounded-3xl border border-slate-200 bg-white shadow-sm">
      <div className="border-b border-slate-100 px-5 py-4">
        <h2 className="text-lg font-bold text-slate-900">ჩატი აგენტთან</h2>
        <p className="mt-1 text-sm text-slate-500">
          აღწერე, რას ეძებ — აგენტი მოთხოვნებს გადაამოწმებს.
        </p>
      </div>

      <div className="flex-1 space-y-4 overflow-y-auto p-5" aria-live="polite">
        {messages.map((message) => (
          <div
            key={message.id}
            className={`flex ${message.role === "user" ? "justify-end" : "justify-start"}`}
          >
            <p
              className={`max-w-[88%] whitespace-pre-wrap rounded-2xl px-4 py-3 text-sm leading-6 ${
                message.role === "user"
                  ? "bg-indigo-600 text-white"
                  : "bg-slate-100 text-slate-700"
              }`}
            >
              {message.content || (busy ? "ვმუშაობ მოთხოვნაზე..." : "")}
            </p>
          </div>
        ))}

        {steps.length > 0 && (
          <div className="rounded-2xl border border-indigo-100 bg-indigo-50/70 p-4">
            <p className="mb-2 text-xs font-bold uppercase tracking-wide text-indigo-700">
              აგენტის ნაბიჯები
            </p>
            <ol className="space-y-2">
              {steps.map((step) => (
                <li key={step.id} className="flex items-start gap-2 text-sm text-slate-700">
                  <span className="mt-1.5 h-2 w-2 shrink-0 rounded-full bg-indigo-500" />
                  {step.label}
                </li>
              ))}
            </ol>
          </div>
        )}
      </div>

      <form onSubmit={submit} className="border-t border-slate-100 p-4">
        <label
          className="mb-1 block text-xs font-medium text-slate-600"
          htmlFor="agent-mandate-id"
        >
          წინასწარ რეგისტრირებული mandate ID (შესყიდვისთვის)
        </label>
        <input
          id="agent-mandate-id"
          value={mandateId}
          onChange={(event) => onMandateIdChange(event.target.value)}
          maxLength={36}
          placeholder="UUID"
          className="mb-3 w-full rounded-xl border border-slate-200 px-3 py-2 text-xs"
        />
        <label className="sr-only" htmlFor="agent-message">
          შეტყობინება
        </label>
        <div className="flex items-end gap-3">
          <textarea
            id="agent-message"
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            maxLength={4000}
            rows={2}
            placeholder="მაგალითად: მინდა ლეპტოპი 16GB RAM-ით..."
            className="min-h-12 flex-1 resize-y rounded-xl border border-slate-200 px-4 py-3 text-sm outline-none transition focus:border-indigo-400"
          />
          <button
            type="submit"
            disabled={busy || !draft.trim()}
            className="rounded-xl bg-indigo-600 px-4 py-3 text-sm font-semibold text-white transition hover:bg-indigo-700 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {busy ? "მუშაობს..." : "გაგზავნა"}
          </button>
        </div>
      </form>
    </section>
  );
}

export function describeAgentStep(
  step: unknown,
  tool: unknown,
): string {
  if (step === "tool_call") {
    const tools: Record<string, string> = {
      search_products: "პროდუქტების ძიება",
      get_product: "პროდუქტის დეტალების მიღება",
      get_quote: "შეთავაზების მიღება",
      request_purchase: "შესყიდვის მოთხოვნის გაგზავნა",
    };
    const label = typeof tool === "string" ? tools[tool] ?? "ინსტრუმენტის გაშვება" : "ინსტრუმენტის გაშვება";
    return `${label} მიმდინარეობს…`;
  }
  if (step === "tool_result") return "ინსტრუმენტის პასუხი მიღებულია.";
  if (step === "accepted") return "მოთხოვნა მიღებულია.";
  if (step === "normalizing_requirements") return "მოთხოვნების დაზუსტება მიმდინარეობს.";
  if (step === "generating") return "შესაბამისი პროდუქტების ძიება გრძელდება.";
  if (step === "enriching_candidates") return "პროდუქტების მონაცემები მოწმდება.";
  if (step === "tool_budget_exhausted") return "ინსტრუმენტების ლიმიტი ამოიწურა.";
  return "აგენტის ნაბიჯი სრულდება.";
}
