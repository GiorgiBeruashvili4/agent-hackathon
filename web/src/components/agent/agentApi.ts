import type {
  ApprovalDecision,
  ApprovalDecisionPayload,
  ApprovalEvent,
  SseEvent,
} from "./types";

const agentApiUrl = (
  import.meta.env.VITE_AGENT_API_URL || "http://localhost:8000"
).replace(/\/$/, "");
const controlApiUrl = (
  import.meta.env.VITE_CONTROL_API_URL || "http://localhost:8002"
).replace(/\/$/, "");

export async function streamPost(
  url: string,
  payload: unknown,
  onEvent: (event: SseEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(payload),
    signal,
  });

  if (!response.ok) {
    const body = await response.text();
    let message = `სერვერმა შეცდომა დააბრუნა (${response.status}).`;
    try {
      const parsed: unknown = JSON.parse(body);
      if (isRecord(parsed) && typeof parsed.detail === "string") {
        message = parsed.detail;
      }
    } catch {
      if (body.trim()) message = body;
    }
    throw new Error(message);
  }
  if (!response.body) {
    throw new Error("სერვერის ნაკადი მიუწვდომელია.");
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let eventName = "message";
  let dataLines: string[] = [];
  let receivedDone = false;

  const dispatch = () => {
    if (dataLines.length === 0) {
      eventName = "message";
      return;
    }
    const rawData = dataLines.join("\n");
    let data: Record<string, unknown>;
    try {
      const parsed: unknown = JSON.parse(rawData);
      data = isRecord(parsed) ? parsed : { value: parsed };
    } catch {
      data = { message: rawData };
    }
    receivedDone ||= eventName === "done";
    onEvent({ event: eventName, data });
    eventName = "message";
    dataLines = [];
  };

  const processLine = (line: string) => {
    const normalized = line.endsWith("\r") ? line.slice(0, -1) : line;
    if (normalized === "") {
      dispatch();
      return;
    }
    if (normalized.startsWith(":")) return;
    const separator = normalized.indexOf(":");
    const field = separator < 0 ? normalized : normalized.slice(0, separator);
    const value = separator < 0 ? "" : normalized.slice(separator + 1).replace(/^ /, "");
    if (field === "event") eventName = value;
    if (field === "data") dataLines.push(value);
  };

  try {
    while (true) {
      const { done, value } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      const lines = buffer.split("\n");
      buffer = lines.pop() ?? "";
      lines.forEach(processLine);
      if (receivedDone) {
        await reader.cancel();
        return;
      }
      if (done) {
        if (buffer) processLine(buffer);
        dispatch();
        return;
      }
    }
  } finally {
    reader.releaseLock();
  }
}

export async function submitApprovalDecision(
  approval: ApprovalEvent,
  decision: ApprovalDecision,
  reason?: string,
): Promise<void> {
  const payload: ApprovalDecisionPayload = {
    approval_id: approval.approval_id,
    purchase_request_id: approval.request_id,
    order_id: approval.order_id,
    decision,
  };
  if (reason?.trim()) payload.reason = reason.trim();

  const response = await fetch(agentEndpoint("/approvals"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    const body = await response.text();
    let message = `დამტკიცების მოთხოვნა ვერ გაიგზავნა (${response.status}).`;
    try {
      const parsed: unknown = JSON.parse(body);
      if (isRecord(parsed) && typeof parsed.detail === "string") {
        message = parsed.detail;
      }
    } catch {
      if (body.trim()) message = body;
    }
    throw new Error(message);
  }
}

export function agentEndpoint(path: string): string {
  if (import.meta.env.DEV && agentApiUrl === "http://localhost:8000") {
    return `/agent-api${path}`;
  }
  return `${agentApiUrl}${path}`;
}

export function controlEndpoint(path: string): string {
  if (import.meta.env.DEV && controlApiUrl === "http://localhost:8002") {
    return `/control-api${path}`;
  }
  return `${controlApiUrl}${path}`;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
