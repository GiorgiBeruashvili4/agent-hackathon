export type RequirementOutcome =
  | "match"
  | "mismatch"
  | "contradiction"
  | "unverified";

export interface RequirementComparison {
  key: string;
  label_ge: string;
  op: string;
  requested_value: unknown;
  title_value: unknown;
  spec_value: unknown;
  outcome: RequirementOutcome;
  outcome_ge: string;
  explanation_ge: string;
}

export interface ProductComparison {
  product_id: string | null;
  merchant_id: string | null;
  title: string;
  price_gel?: string | number | null;
  available: boolean | null;
  must_have: RequirementComparison[];
}

export interface ApprovalEvent {
  approval_id: string | null;
  request_id: string | null;
  order_id: string | null;
  status: string;
}

export type ApprovalDecision = "approve" | "reject";

export interface ApprovalDecisionPayload {
  approval_id: string | null;
  purchase_request_id: string | null;
  order_id: string | null;
  decision: ApprovalDecision;
  reason?: string;
}

export interface RequirementRuleSnapshot {
  key: string;
  op: string;
  value: unknown;
}

export interface RequirementsSnapshot {
  category: string;
  must_have: RequirementRuleSnapshot[];
  nice_to_have: RequirementRuleSnapshot[];
  budget_gel: number | null;
  deliver_by: string | null;
  city: string | null;
}

export interface SelectedOrder {
  order_id: string | null;
  product: Record<string, unknown> | null;
}

export interface DeliveryVerdict {
  verdict: "OK" | "MISMATCH" | "UNCLEAR";
  evidence: string[];
  summary_ka: string;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
}

export interface AgentStep {
  id: string;
  label: string;
}

export interface SseEvent {
  event: string;
  data: Record<string, unknown>;
}
