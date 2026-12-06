import type { ComponentType } from "react";

interface OrderTimelineOrder {
  order_id: string;
  amount_gel: number;
  state: string;
  timestamps: Record<string, string>;
  lock_sig?: string;
  release_sig?: string;
  refund_sig?: string;
}

interface OrderTimelineProps {
  order: OrderTimelineOrder;
  controlEventsUrl?: string;
}

declare const OrderTimeline: ComponentType<OrderTimelineProps>;
export default OrderTimeline;
