# Trustcart web

The Georgian React UI provides chat over the agent's POST-SSE `/chat` route,
product comparisons, an approval decision panel, and delivery verification over
`/delivery-check`.

Run the API services and then start the UI:

```powershell
cd web
npm install
npm run dev
```

In development, the default agent and Control URLs are `http://localhost:8000`
and `http://localhost:8002`; Vite proxies these through `/agent-api` and
`/control-api`. Override them with `VITE_AGENT_API_URL` or
`VITE_CONTROL_API_URL` when deploying. The approval client sends
`POST /approvals` with nullable `approval_id`,
`purchase_request_id`, and `order_id`, plus `decision` (`approve` or `reject`)
and an optional `reason`. The client includes `X-Approval-Secret`, configured
with `VITE_APPROVAL_SECRET` or defaulting locally to
`dev-approval-secret-change-me`; Control's `CONTROL_APPROVAL_SECRET` must match.
Approval decisions are sent as lowercase `approve` or `reject`.
`ApprovalPanel` also accepts an `onApprovalDecision` callback to adapt to a
future Control schema.

Purchase requests require the UUID of a mandate already registered with Control.
Enter that mandate ID in the chat panel; the agent does not create or sign
mandates.
