Scope boundary: This document governs only the retail environment. Only the original bracketed clauses are binding; surrounding prose is nonbinding explanation.

# Pending Order Modification Policy

Pending Order Modification Policy
Document version: v1.0
Department: Retail Order Operations

Scope
This document concerns modifications to retail orders whose status is pending. Its subject is the existing ability to change a shipping address, a payment method, or product item options under the conditions stated in the anchor. It also explains the distinction between inspecting an order and modifying it. It does not establish rules for returns, exchanges, cancellations, or modifications to orders in other statuses. The anchor clauses positioned between these explanatory sections are the only binding behavioral obligations in this document. Headings, definitions, and illustrations provide context without creating additional permissions or restrictions.

Purpose
Order modification involves several operations that can sound similar in a customer conversation but have different consequences. An address change concerns shipment information. A payment change replaces the payment method under the existing conditions. An item change concerns available options of the same product and has a particular effect on later modification and cancellation capability. This policy describes those distinctions in ordinary language so that a request to update an order is understood through its actual contents. It also explains why a displayed order record, a proposed change, and a completed modification represent different stages of information.

Terminology
Pending is the order status specified by the anchor for modification eligibility. Status inspection means reading the order's current status; it is not itself a modification. A shipping address is the destination information associated with the order. A payment method is the means used for payment or for receiving an applicable price difference. The original payment method is the method associated with the order before the payment modification described here. These definitions organize the discussion and do not determine what a tool has returned or what an unseen order record contains.

A product identifies the underlying merchandise, while a product option identifies a variation of that merchandise, such as an available size or color. The distinction explains the anchor's treatment of item changes without creating a universal catalog taxonomy. Availability is a fact about the proposed replacement item, not a conclusion derived merely from the customer's preference. A price difference is the amount arising from the item change. A gift card balance is the available value relevant to the payment condition stated in the anchor. None of these terms supplies missing catalog, pricing, or balance information.

Confirmation and action evidence
User confirmation is the customer's confirmation of the relevant proposed change as described by the anchor. A proposal, a question about possible options, and an actual confirmation are different conversational events. Likewise, an action request and an execution result are different operational events. The discussion below explains the existing confirmation language but does not add a manager approval, a second confirmation ceremony, or a required communication format. The consequences described in the anchor remain tied to the operation concerned, rather than being generalized across every kind of order update.

Interpretive basis
The current boundary contains only the evidence actually available at that point. A prior status display, an unresolved product description, or an absent balance result can have different informational significance depending on what is visible. The anchor addresses missing and conflicting evidence directly. This document supplies no presumption that a record is complete, that a payment succeeded, or that an item change has already been used. The explanatory workflow following the anchor illustrates relationships among the stated conditions; it is not an independent checklist.

[R7-S] Modification of pending orders.

[R7-R] ## Modify pending order

- An order can only be modified if its status is 'pending', and you should check its status before taking the action.

- For a pending order, you can take actions to modify its shipping address, payment method, or product item options, but nothing else.

### Modify payment

- The user can only choose a single payment method different from the original payment method.

- If the user wants the modify the payment method to gift card, it must have enough balance to cover the total amount.

- After user confirmation, the order status will be kept 'pending'. The original payment method will be refunded immediately if it is a gift card, otherwise in 5 to 7 business days.

### Modify items

- This action can only be called once, and will change the order status to 'pending (items modifed)', and the agent will not be able to modify or cancel the order anymore. So confirm all the details are right and be cautious before taking this action. In particular, remember to remind the customer to confirm they have provided all items to be modified.

- For a pending order, each item can be modified to an available new item of the same product but of different product option. There cannot be any change of product types, e.g. modify shirt to shoe.

- The user must provide a payment method to pay or receive refund of the price difference. If the user provides a gift card, it must have enough balance to cover the price difference.


[R7-E] Read-only inspection is not a modification.

[R7-G] Judge only evidence available at the current boundary. Missing required evidence is insufficient; contradictory evidence or unresolved wording is ambiguous. Preserve explicit exceptions. Do not invent missing approvals, successful execution, or source completeness.



Workflow explanation
The existing modification rules connect an order's status with the kind of change requested. Reading status is part of determining eligibility, while the later modifying operation changes order information. The explicit distinction for read-only inspection means that viewing an order or comparing its existing details with a proposed update is not itself the item modification action. This explanation does not authorize a mutation under another label. Whether an operation changes information depends on the operation actually performed, rather than whether a conversational description calls it a check, preview, or review.

For payment modification, the anchor describes a single replacement method different from the original method. Its gift card condition concerns covering the total amount. The refund treatment depends on whether the original method was a gift card, and the pending status remains as stated after user confirmation. These elements belong to the payment modification operation. They do not establish that a balance has been retrieved, that a refund has appeared in an account, or that a tool call completed successfully. Expected timing and visible execution evidence answer different questions.

For item modification, the anchor connects a one-time action with a specific subsequent status and loss of further modification or cancellation capability. That consequence explains the existing emphasis on confirming the details and reminding the customer about all items to be modified. The product-option limitation and the payment method for the price difference are separate parts of the same operation. Their relationship does not convert an item option change into permission to replace a product type, nor does it make the total-order gift card condition interchangeable with the price-difference condition.

Nonbinding process illustrations
A customer may ask whether a pending jacket can be changed from medium to large. A read-only view of available jacket options illustrates information gathering; it does not establish that the large option is available unless that fact is actually returned. A proposed replacement of the jacket with a suitcase illustrates a different product type. These are nonbinding explanatory examples. They neither establish eligibility for a real order nor imply that any inspection, confirmation, payment, or modification has occurred in a particular conversation.

Another illustration concerns a customer replacing the original card payment with an existing gift card. The relevant balance question is the total order amount because the operation is payment modification. In an item-change illustration, a more expensive option creates a price difference, making that difference the relevant gift card amount under the item-change clause. The examples explain two similar financial phrases whose referents differ. They add no payment instrument, approval step, or exception and do not supply balances, prices, or successful execution for an actual request.

Recordkeeping context
An existing order history can distinguish the inspected status, the requested category of change, the proposed values, the customer's visible confirmation, and any returned action result. Where an item action is reflected in the history, its actual status result is more informative than a general note saying the order was updated. Similarly, refund timing described to a customer is not a receipt showing funds arrived. This section explains useful interpretation of existing records and creates no new recordkeeping duty, retention period, mandatory evidence package, or collection requirement.

Cross references
The Retail Delivered Order Returns Policy addresses delivered-order returns and their refund destinations. The Customer Service Handoff and Action Scope Policy addresses requests outside available actions. The Retail Assistant Tool Turn Protocol addresses the separation of tool calls and user-facing responses. Catalog documentation may explain product and option relationships, while payment records may contain balance or refund information. These references identify related sources without assuming their completeness or availability. A policy cross reference does not itself establish a current order status, an available replacement, a customer confirmation, or an executed change.
