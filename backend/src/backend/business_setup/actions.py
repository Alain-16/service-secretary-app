"""The agents, and every action that they can ask to do.

These lists are code, not settings. So nobody can remove an action from the
critical list by changing the database, and no agent can invent an action.
"""

from enum import StrEnum


class AgentName(StrEnum):
    RECEPTIONIST = "receptionist"
    OWNER_COPILOT = "owner_copilot"
    OPERATIONS_TOOL = "operations_tool"
    CALL_SUMMARY = "call_summary"
    DOCUMENT_READER = "document_reader"
    PICTURE_READER = "picture_reader"
    FIELD_NOTES = "field_notes"
    ESTIMATE_DRAFTER = "estimate_drafter"


class Action(StrEnum):
    # The owner can grant these.
    SAVE_CUSTOMER_REQUEST = "save_customer_request"
    RESERVE_APPOINTMENT = "reserve_appointment"
    RESCHEDULE_APPOINTMENT = "reschedule_appointment"
    CANCEL_APPOINTMENT = "cancel_appointment"
    SEND_CONFIRMATION = "send_confirmation"
    SEND_REMINDER = "send_reminder"
    TRANSFER_CALL = "transfer_call"
    DRAFT_WORK_ORDER = "draft_work_order"
    UPDATE_SPREADSHEET = "update_spreadsheet"
    CREATE_DOCUMENT_FROM_TEMPLATE = "create_document_from_template"

    # Critical: the owner approves each one, every time.
    GIVE_DISCOUNT = "give_discount"
    ISSUE_REFUND = "issue_refund"
    GIVE_CREDIT = "give_credit"
    WRITE_OFF_BALANCE = "write_off_balance"
    SEND_INVOICE = "send_invoice"
    REQUEST_DEPOSIT = "request_deposit"
    CHANGE_PAYMENT_PLAN = "change_payment_plan"
    SEND_PURCHASE_ORDER = "send_purchase_order"
    CHANGE_PRICE = "change_price"
    SEND_CUSTOM_ESTIMATE = "send_custom_estimate"
    COMMIT_OUTSIDE_RULES = "commit_outside_rules"
    CHANGE_VISIT_WITHOUT_CUSTOMER = "change_visit_without_customer"
    DELETE_RECORD = "delete_record"
    SHARE_SENSITIVE_DETAILS = "share_sensitive_details"
    CHANGE_SETTINGS = "change_settings"
    SUBMIT_PERMIT = "submit_permit"
    MAKE_SAFETY_STATEMENT = "make_safety_statement"


# What the owner reads when deciding.
GRANTABLE_ACTIONS = {
    Action.SAVE_CUSTOMER_REQUEST: "Save a customer's details and what they need",
    Action.RESERVE_APPOINTMENT: "Book a routine visit, within your business rules",
    Action.RESCHEDULE_APPOINTMENT: "Move a visit when the customer agrees",
    Action.CANCEL_APPOINTMENT: "Cancel a visit when the customer agrees",
    Action.SEND_CONFIRMATION: "Send a confirmation of a booked visit",
    Action.SEND_REMINDER: "Send a reminder about a visit or an approved quote",
    Action.TRANSFER_CALL: "Transfer a call to a person on your list",
    Action.DRAFT_WORK_ORDER: "Prepare a draft work order",
    Action.UPDATE_SPREADSHEET: "Add or update rows in a spreadsheet you agreed on",
    Action.CREATE_DOCUMENT_FROM_TEMPLATE: "Fill in one of your approved templates",
}
CRITICAL_ACTIONS = {
    Action.GIVE_DISCOUNT: "Give a discount",
    Action.ISSUE_REFUND: "Pay money back",
    Action.GIVE_CREDIT: "Give a customer credit",
    Action.WRITE_OFF_BALANCE: "Cancel an amount that a customer owes",
    Action.SEND_INVOICE: "Send an invoice",
    Action.REQUEST_DEPOSIT: "Ask for a deposit",
    Action.CHANGE_PAYMENT_PLAN: "Change how a customer pays over time",
    Action.SEND_PURCHASE_ORDER: "Order from a supplier",
    Action.CHANGE_PRICE: "Change a price",
    Action.SEND_CUSTOM_ESTIMATE: "Send an estimate that is not a standard price",
    Action.COMMIT_OUTSIDE_RULES: "Promise extra work or a visit after hours",
    Action.CHANGE_VISIT_WITHOUT_CUSTOMER: (
        "Move or cancel a confirmed visit without the customer's agreement"
    ),
    Action.DELETE_RECORD: "Delete a record",
    Action.SHARE_SENSITIVE_DETAILS: "Share sensitive details",
    Action.CHANGE_SETTINGS: "Change your rules, permissions or connected accounts",
    Action.SUBMIT_PERMIT: "Submit a permit or a compliance statement",
    Action.MAKE_SAFETY_STATEMENT: "Say anything about safety beyond approved answers",
}
