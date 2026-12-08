"""Deterministic mock tools that force sequential multi-loop reasoning."""

import json

TOOL_SCHEMAS = [
    {
        "type": "function",
        "name": "list_flagged_invoices",
        "description": "Return the list of invoice IDs currently flagged for audit.",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
    {
        "type": "function",
        "name": "get_invoice",
        "description": "Fetch vendor_id, invoice_date, currency, and billed_amount for one invoice.",
        "parameters": {
            "type": "object",
            "properties": {"invoice_id": {"type": "string"}},
            "required": ["invoice_id"],
        },
    },
    {
        "type": "function",
        "name": "get_fx_rate",
        "description": "Fetch the official FX rate to convert 1 unit of currency into USD on a given date (YYYY-MM-DD).",
        "parameters": {
            "type": "object",
            "properties": {
                "currency": {"type": "string"},
                "date": {"type": "string"},
            },
            "required": ["currency", "date"],
        },
    },
    {
        "type": "function",
        "name": "get_ledger_payment",
        "description": "Fetch the actual USD amount wired in the bank ledger for an invoice.",
        "parameters": {
            "type": "object",
            "properties": {"invoice_id": {"type": "string"}},
            "required": ["invoice_id"],
        },
    },
    {
        "type": "function",
        "name": "get_vendor_contact",
        "description": "Fetch vendor name, billing email, and settlement policy by vendor_id.",
        "parameters": {
            "type": "object",
            "properties": {"vendor_id": {"type": "string"}},
            "required": ["vendor_id"],
        },
    },
]

_INVOICES = {
    "INV-8841": {
        "invoice_id": "INV-8841",
        "vendor_id": "V-204",
        "invoice_date": "2026-11-18",
        "currency": "EUR",
        "billed_amount": 12500.00,
    },
    "INV-8842": {
        "invoice_id": "INV-8842",
        "vendor_id": "V-319",
        "invoice_date": "2026-11-22",
        "currency": "GBP",
        "billed_amount": 8400.00,
    },
}

_FX_RATES = {
    ("EUR", "2026-11-18"): 1.0840,
    ("GBP", "2026-11-22"): 1.2650,
}

_LEDGER = {
    "INV-8841": {"invoice_id": "INV-8841", "paid_usd": 13900.00, "wire_ref": "WR-9011"},
    "INV-8842": {"invoice_id": "INV-8842", "paid_usd": 10426.00, "wire_ref": "WR-9012"},
}

_VENDORS = {
    "V-204": {
        "vendor_id": "V-204",
        "name": "Nordic Compute GmbH",
        "billing_email": "ar@nordic-compute.example",
        "overpayment_policy": "Issue credit note within 5 business days",
    },
    "V-319": {
        "vendor_id": "V-319",
        "name": "Thames Cloud Ltd",
        "billing_email": "finance@thames-cloud.example",
        "underpayment_policy": "Remit top-up wire within 10 business days",
    },
}


def execute_tool(name: str, arguments_json: str) -> str:
    """Execute one local mock tool and return a JSON string."""
    args = json.loads(arguments_json or "{}")
    if name == "list_flagged_invoices":
        res = {"flagged_invoices": list(_INVOICES.keys())}
    elif name == "get_invoice":
        res = _INVOICES.get(args.get("invoice_id", ""), {"error": "unknown invoice_id"})
    elif name == "get_fx_rate":
        key = (str(args.get("currency", "")).upper(), str(args.get("date", "")))
        rate = _FX_RATES.get(key)
        res = {"currency": key[0], "date": key[1], "usd_per_unit": rate} if rate else {"error": "rate not found"}
    elif name == "get_ledger_payment":
        res = _LEDGER.get(args.get("invoice_id", ""), {"error": "ledger entry not found"})
    elif name == "get_vendor_contact":
        res = _VENDORS.get(args.get("vendor_id", ""), {"error": "unknown vendor_id"})
    else:
        res = {"error": f"unknown tool: {name}"}
    return json.dumps(res)
