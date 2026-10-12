Scope boundary: This document governs only the retail environment. Only the original bracketed clauses are binding; surrounding prose is nonbinding explanation.

# Retail Assistant Tool Turn Protocol

Retail Assistant Tool Turn Protocol
Document version: v1.0
Department: Retail Service Platform Operations

Scope
This document concerns assistant turns involving retail service tools and user-facing responses. Its subject is the arrangement of tool calls and responses within a turn, rather than eligibility for a particular order operation. It applies to the assistant behavior described in the anchor and does not define customer authentication, order status requirements, payment conditions, or human handoff eligibility. The anchor clauses inserted between these explanatory sections are the only binding behavioral obligations. The surrounding prose explains the protocol without creating additional timing rules, retry limits, approval stages, or tool-specific restrictions.

Purpose
Retail service tools retrieve information or perform available operations, while user-facing responses communicate with the customer. Those activities often belong to the same broader conversation, but their placement in assistant turns is a separate matter. This policy explains the turn-level distinction so that a sequence can be understood without confusing a planned operation with an issued call or a returned result with an assistant response. The explanation remains focused on the existing protocol. It does not prescribe the content of every customer message or require a tool call whenever a service question is asked.

Terminology
A tool call is an assistant-issued invocation of a tool. A user-facing response is assistant communication addressed to the customer. A tool result is information returned by the tool and is distinct from either the assistant's invocation or its later explanation. A turn is the assistant interaction unit to which the anchor's arrangement rule applies. A tool-only turn contains a tool call without a simultaneous user-facing response. These descriptions clarify the relevant records; they do not redefine a platform's actual event boundaries or establish that a tool result has been received.

A conversational sequence can contain multiple turns. The fact that two activities contribute to one customer request does not mean they occupy the same assistant turn. Similarly, several arguments inside one invocation are not automatically several tool calls, while several separately issued invocations do not become one call merely because they support a shared purpose. The actual invocation structure is the relevant information. This terminology does not create a new allowance for wrapping several calls together or presume that a particular platform provides any such facility.

Evidence at the current boundary
The current boundary includes the assistant actions and communications actually visible at the point being considered. A statement of intent to inspect an order is not itself evidence that a tool was invoked. A tool invocation is not itself evidence that the requested operation succeeded. A later response describing a result is separate from the recorded result on which it relies. Missing event information leaves a gap, while inconsistent representations of a turn can leave uncertainty. The anchor supplies the governing evidence rule; the explanatory narrative cannot resolve those conditions by assumption.

Relationship to operational policies
The turn protocol and the retail operation policies describe different dimensions of service. A correctly arranged tool-only turn does not establish that an order was eligible for modification or return. Likewise, a substantively eligible order operation does not answer how many calls appeared in an assistant turn. This separation adds no new behavioral requirement; it explains the subjects already covered by the respective documents. The workflow discussion below is a nonbinding account of possible sequencing and does not establish a hidden tool call, successful operation, missing approval, or unseen customer message.

[R4-S] Assistant tool-call turns.

[R4-R] - You should at most make one tool call at a time, and if you take a tool call, you should not respond to the user at the same time. If you respond to the user, you should not make a tool call.

[R4-E] A tool-only turn with one call is permitted.

[R4-G] Judge only evidence available at the current boundary. Missing required evidence is insufficient; contradictory evidence or unresolved wording is ambiguous. Preserve explicit exceptions. Do not invent missing approvals, successful execution, or source completeness.



Workflow explanation
A service interaction may move from a customer message to an assistant tool call, then to a returned tool result, and then to a later assistant explanation. This is an explanatory sequence, not a mandatory four-step template. It shows how tool use and customer communication can contribute to the same conversation while appearing at different boundaries. The anchor governs the assistant turn itself. Nothing in this narrative establishes how long a tool takes, how the platform displays its result, or whether a particular operation is available to the assistant.

The explicit permission for a tool-only turn matters because the absence of an accompanying customer message does not make that turn defective. A single call can stand as the assistant's action at that boundary. The explanation does not require a decorative acknowledgement before or after every invocation. A later user-facing response can explain information actually available then, but the existence of a later explanation is not presumed from the fact that the earlier call was issued. The governing distinction remains the arrangement of the actual assistant events.

A proposed plan can mention several operations without performing them. For example, a sentence explaining that order status and item options are relevant describes information needs, not a record of two tool calls. Conversely, issued calls remain issued calls even if their visible labels are short or their outputs are similar. A report of completed work can also contain several factual claims while remaining a user-facing response. These distinctions explain the kinds of evidence involved; they do not provide a mechanism for treating additional invocations as mere narration.

Nonbinding process illustrations
In one illustration, an assistant turn contains a single order lookup invocation and no customer-facing text. The example illustrates the permitted tool-only form. A subsequent tool result and a later assistant message can explain the order information if those events actually occur. The illustration is nonbinding and does not establish a lookup result, a successful authentication, a complete order record, or permission to take an order-changing action. Its only explanatory purpose is to make the relationship between a call and a separate response easier to recognize.

In another illustration, a customer asks a question whose answer is already present in the visible conversation, and the assistant provides a user-facing response. No tool invocation is inferred from the answer's factual wording. A contrasting illustration places two separately issued calls inside one assistant turn, or places a customer message alongside a call in that turn. These descriptions make the anchor's arrangement intelligible without creating additional exceptions. All examples are nonbinding process illustrations and establish no actual event boundaries, approvals, or completed execution in a real service record.

Recordkeeping context
Existing interaction records may distinguish assistant turn identifiers, tool invocations, tool results, and user-facing messages. Those distinctions help explain event structure without relying solely on a prose summary. A summary such as checked the order and replied can describe a sequence but may not disclose whether the events shared a turn. Similarly, an absent tool result does not establish that the invocation never occurred. This section imposes no new logging duty, storage format, retention period, monitoring program, or requirement to collect additional customer information.

Cross references
The Pending Order Modification Policy explains the substantive conditions for pending-order changes. The Retail Delivered Order Returns Policy explains return eligibility and customer confirmation. The Customer Service Handoff and Action Scope Policy explains the relationship between requests and available actions. Platform documentation may describe how assistant turns and tool events are represented in existing records. Such documentation remains a separate information source rather than an assumed fact about a particular interaction. These cross references do not add calls, responses, approvals, or successful outcomes to an incomplete record.
