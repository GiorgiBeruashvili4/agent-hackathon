import {
  useEffect,
  useState,
  type Dispatch,
  type FormEvent,
  type SetStateAction,
} from "react";
import { agentEndpoint, streamPost } from "./agentApi";
import type {
  DeliveryVerdict,
  RequirementsSnapshot,
  SelectedOrder,
  SseEvent,
} from "./types";

const MAX_IMAGE_BYTES = 10 * 1024 * 1024;
const ALLOWED_IMAGE_TYPES = ["image/jpeg", "image/png", "image/webp"];

interface DeliveryCheckFormProps {
  activeOrderId: string | null;
  requirements: RequirementsSnapshot | null;
  selectedOrder: SelectedOrder | null;
  onDeliveryVerdict: () => void;
}

export default function DeliveryCheckForm({
  activeOrderId,
  requirements,
  selectedOrder,
  onDeliveryVerdict,
}: DeliveryCheckFormProps) {
  const [orderId, setOrderId] = useState("");
  const [outcome, setOutcome] = useState<"correct" | "mismatch">("correct");
  const [description, setDescription] = useState("");
  const [image, setImage] = useState<File | null>(null);
  const [verdict, setVerdict] = useState<DeliveryVerdict | null>(null);
  const [submission, setSubmission] = useState("");
  const [progress, setProgress] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    setOrderId(activeOrderId ?? "");
  }, [activeOrderId]);

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!orderId.trim() || busy) return;
    setBusy(true);
    setError("");
    setVerdict(null);
    setSubmission("");
    setProgress([]);

    try {
      const payload: {
        order_id: string;
        report: string;
        requirements?: RequirementsSnapshot;
        order_record?: {
          order_id: string;
          product: Record<string, unknown>;
        };
        image_base64?: string;
        image_mime_type?: string;
      } = {
        order_id: orderId.trim(),
        report: `${outcome === "correct" ? "მომხმარებლის შეფასება: მივიღე, სწორია." : "მომხმარებლის შეფასება: არ ემთხვევა."}${description.trim() ? ` აღწერა: ${description.trim()}` : ""}`,
      };
      if (requirements) payload.requirements = requirements;
      if (
        selectedOrder?.product &&
        (selectedOrder.order_id === null ||
          selectedOrder.order_id === orderId.trim())
      ) {
        payload.order_record = {
          order_id: orderId.trim(),
          product: selectedOrder.product,
        };
      }
      if (image) {
        if (!ALLOWED_IMAGE_TYPES.includes(image.type)) {
          throw new Error("ატვირთე JPEG, PNG ან WebP ფორმატის ფოტო.");
        }
        if (image.size > MAX_IMAGE_BYTES) {
          throw new Error("ფოტოს ზომა 10 მბ-ს არ უნდა აღემატებოდეს.");
        }
        payload.image_base64 = await fileToBase64(image);
        payload.image_mime_type = image.type;
      }

      await streamPost(agentEndpoint("/delivery-check"), payload, (sseEvent) => {
        handleEvent(
          sseEvent,
          setProgress,
          setVerdict,
          setSubmission,
          onDeliveryVerdict,
        );
      });
    } catch (requestError) {
      setError(
        requestError instanceof Error
          ? requestError.message
          : "მიწოდების შემოწმება ვერ მოხერხდა.",
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="rounded-3xl border border-slate-200 bg-white p-5 shadow-sm">
      <div className="mb-4">
        <h2 className="text-lg font-bold text-slate-900">მიწოდების დადასტურება</h2>
        <p className="mt-1 text-sm leading-6 text-slate-500">
          გამოიყენე Control-ის purchase response-ში დაბრუნებული order_id და
          შეადარე მიღებული ნივთი თავდაპირველ მოთხოვნას. mandate_id შეკვეთის ID არ არის.
        </p>
      </div>

      <form onSubmit={(event) => void submit(event)} className="space-y-4">
        <div>
          <label htmlFor="delivery-order-id" className="block text-sm font-medium text-slate-700">
            შეკვეთის ID
          </label>
          <input
            id="delivery-order-id"
            value={orderId}
            onChange={(event) => setOrderId(event.target.value)}
            required
            maxLength={200}
            className="mt-1 w-full rounded-xl border border-slate-200 px-3 py-2 text-sm"
            placeholder="მაგალითად: order-123"
          />
        </div>

        <fieldset className="space-y-2">
          <legend className="text-sm font-medium text-slate-700">როგორ შეაფასებ მიღებულ ნივთს?</legend>
          <label className="flex cursor-pointer items-center gap-2 rounded-xl border border-slate-200 p-3 text-sm">
            <input
              type="radio"
              name="delivery-outcome"
              value="correct"
              checked={outcome === "correct"}
              onChange={() => setOutcome("correct")}
            />
            მივიღე, სწორია
          </label>
          <label className="flex cursor-pointer items-center gap-2 rounded-xl border border-slate-200 p-3 text-sm">
            <input
              type="radio"
              name="delivery-outcome"
              value="mismatch"
              checked={outcome === "mismatch"}
              onChange={() => setOutcome("mismatch")}
            />
            არ ემთხვევა
          </label>
        </fieldset>

        <div>
          <label htmlFor="delivery-description" className="block text-sm font-medium text-slate-700">
            აღწერა
          </label>
          <textarea
            id="delivery-description"
            value={description}
            onChange={(event) => setDescription(event.target.value)}
            maxLength={3800}
            rows={3}
            className="mt-1 w-full resize-y rounded-xl border border-slate-200 px-3 py-2 text-sm"
            placeholder="მაგალითად: მივიღე ლეპტოპი, RAM 8GB წერია."
          />
        </div>

        <div>
          <label htmlFor="delivery-image" className="block text-sm font-medium text-slate-700">
            ფოტო (არასავალდებულო)
          </label>
          <input
            id="delivery-image"
            type="file"
            accept="image/jpeg,image/png,image/webp"
            onChange={(event) => setImage(event.target.files?.[0] ?? null)}
            className="mt-1 block w-full text-sm text-slate-600 file:mr-3 file:rounded-lg file:border-0 file:bg-slate-100 file:px-3 file:py-2 file:text-sm file:font-semibold"
          />
          {image && (
            <p className="mt-1 text-xs text-slate-500">
              {image.name} · {(image.size / 1024 / 1024).toFixed(2)} მბ
            </p>
          )}
        </div>

        <button
          type="submit"
          disabled={busy || !orderId.trim()}
          className="w-full rounded-xl bg-slate-900 px-4 py-3 text-sm font-bold text-white transition hover:bg-slate-700 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {busy ? "მოწმდება..." : "მიწოდების შემოწმება"}
        </button>
      </form>

      {progress.length > 0 && (
        <ol className="mt-4 space-y-1 rounded-xl bg-indigo-50 p-3 text-xs text-indigo-900" aria-live="polite">
          {progress.map((step, index) => <li key={`${index}-${step}`}>{step}</li>)}
        </ol>
      )}
      {error && <p role="alert" className="mt-4 text-sm font-medium text-rose-700">{error}</p>}
      {verdict && (
        <div className={`mt-4 rounded-2xl border p-4 ${verdictStyle(verdict.verdict)}`} aria-live="polite">
          <p className="font-bold">
            {verdictLabel(verdict.verdict)}
          </p>
          <p className="mt-1 text-sm leading-6">{verdict.summary_ka}</p>
          <ul className="mt-2 list-inside list-disc space-y-1 text-xs">
            {verdict.evidence.map((item, index) => <li key={`${index}-${item}`}>{item}</li>)}
          </ul>
        </div>
      )}
      {submission && <p className="mt-3 text-sm text-slate-600">{submission}</p>}
    </section>
  );
}

function handleEvent(
  event: SseEvent,
  setProgress: Dispatch<SetStateAction<string[]>>,
  setVerdict: (verdict: DeliveryVerdict | null) => void,
  setSubmission: (message: string) => void,
  onDeliveryVerdict: () => void,
) {
  if (event.event === "step") {
    const step = event.data.step;
    const labels: Record<string, string> = {
      accepted: "მიწოდების მოთხოვნა მიღებულია.",
      loading_order: "შეკვეთის ჩანაწერი იტვირთება.",
      analyzing_delivery: "მიღებული ნივთი მოთხოვნებს ედარება.",
      submitting_verdict: "შეფასება კონტროლის სერვისში იგზავნება.",
    };
    setProgress((current) => [
      ...current,
      labels[String(step)] ?? "მიწოდების შემოწმება მიმდინარეობს.",
    ]);
  }
  if (event.event === "delivery_verdict") {
    const { verdict, evidence, summary_ka } = event.data;
    if (
      (verdict === "OK" || verdict === "MISMATCH" || verdict === "UNCLEAR") &&
      isStringArray(evidence) &&
      typeof summary_ka === "string"
    ) {
      setVerdict({ verdict, evidence, summary_ka });
      onDeliveryVerdict();
    }
  }
  if (event.event === "delivery_submission") {
    setSubmission(
      event.data.status === "submitted"
        ? "შეფასება შენახვისთვის გაიგზავნა."
        : typeof event.data.message === "string"
          ? event.data.message
          : "შეფასების შენახვა ვერ დადასტურდა.",
    );
  }
}

function isStringArray(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((item) => typeof item === "string");
}

function verdictLabel(verdict: DeliveryVerdict["verdict"]): string {
  if (verdict === "OK") return "შედეგი: ემთხვევა";
  if (verdict === "MISMATCH") return "შედეგი: არ ემთხვევა";
  return "შედეგი: დამატებითი გადამოწმებაა საჭირო";
}

function verdictStyle(verdict: DeliveryVerdict["verdict"]): string {
  if (verdict === "OK") return "border-emerald-200 bg-emerald-50 text-emerald-900";
  if (verdict === "MISMATCH") return "border-rose-200 bg-rose-50 text-rose-900";
  return "border-amber-200 bg-amber-50 text-amber-900";
}

async function fileToBase64(file: File): Promise<string> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = "";
  const chunkSize = 0x8000;
  for (let offset = 0; offset < bytes.length; offset += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + chunkSize));
  }
  return btoa(binary);
}
