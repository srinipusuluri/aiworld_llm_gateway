"""In-process demo tools. All safe: no eval/exec, no network, no filesystem, fake data only."""
from __future__ import annotations

import ast
import hashlib
import importlib
import operator
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

# ---------------------------------------------------------------- calculator (AST only)
_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod,
        ast.Pow: operator.pow}
_UN = {ast.UAdd: operator.pos, ast.USub: operator.neg}
MAX_EXPR_LEN = 200
MAX_NODES = 60


def safe_eval(expr: str) -> float | int:
    if len(expr) > MAX_EXPR_LEN:
        raise ValueError("expression too long")
    try:
        tree = ast.parse(expr.strip(), mode="eval")
    except SyntaxError as exc:
        raise ValueError("invalid expression") from exc
    if sum(1 for _ in ast.walk(tree)) > MAX_NODES:
        raise ValueError("expression too complex")

    def ev(n: ast.AST) -> float | int:
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and type(n.value) in (int, float):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in _BIN:
            a, b = ev(n.left), ev(n.right)
            if isinstance(n.op, ast.Pow) and (abs(b) > 100 or abs(a) > 1e6):
                raise ValueError("exponent out of range")
            return _BIN[type(n.op)](a, b)
        if isinstance(n, ast.UnaryOp) and type(n.op) in _UN:
            return _UN[type(n.op)](ev(n.operand))
        raise ValueError("unsupported expression element")

    try:
        result = ev(tree)
    except ZeroDivisionError as exc:
        raise ValueError("division by zero") from exc
    except OverflowError as exc:
        raise ValueError("result out of range") from exc
    if isinstance(result, float) and (result != result or result in (float("inf"), float("-inf"))):
        raise ValueError("result out of range")
    return result


# ---------------------------------------------------------------- demo dataset (fake PII)
CUSTOMERS: dict[str, dict[str, dict[str, Any]]] = {
    "acme": {
        "C-1001": {"customer_id": "C-1001", "name": "Jane Doe", "tier": "gold",
                   "email": "jane.doe@example.com", "phone": "415-555-0132",
                   "ssn": "123-45-6789", "address": "1 Market St, San Francisco, CA"},
        "C-1002": {"customer_id": "C-1002", "name": "Raj Patel", "tier": "silver",
                   "email": "raj.patel@example.com", "phone": "212-555-0188",
                   "ssn": "234-56-7890", "address": "99 Broadway, New York, NY"},
    },
    "globex": {
        "G-2001": {"customer_id": "G-2001", "name": "Hank Scorpio", "tier": "platinum",
                   "email": "hank@example.net", "phone": "303-555-0101",
                   "ssn": "345-67-8901", "address": "1 Globex Way, Cypress Creek"},
    },
}
INVOICES: dict[str, dict[str, dict[str, Any]]] = {
    "acme": {
        "INV-9001": {"invoice_id": "INV-9001", "customer_id": "C-1001", "amount_usd": 1250.50,
                     "status": "paid", "billing_email": "jane.doe@example.com",
                     "card_number": "4111 1111 1111 1111"},
        "INV-9002": {"invoice_id": "INV-9002", "customer_id": "C-1002", "amount_usd": 89.00,
                     "status": "overdue", "billing_email": "raj.patel@example.com",
                     "card_number": "5555 5555 5555 4444"},
    },
    "globex": {
        "INV-7001": {"invoice_id": "INV-7001", "customer_id": "G-2001", "amount_usd": 99999.0,
                     "status": "open", "billing_email": "hank@example.net",
                     "card_number": "4012 8888 8888 1881"},
    },
}
KB_DOCS = {
    "acme": ["Refund policy: refunds are issued within 14 days of purchase.",
             "Support hours are 9am to 6pm Pacific, Monday through Friday.",
             "Enterprise SSO is configured under Settings > Security."],
    "globex": ["Globex warranty covers 24 months from delivery.",
               "Escalations go to the regional operations director."],
}
CASES: dict[str, dict[str, dict[str, Any]]] = {}  # tenant -> case_id -> case (demo write store)


@dataclass
class ToolCtx:
    tenant_id: str
    application_id: str | None
    app: Any = None  # FastAPI app (for optional integrations)


def _need(tenant: dict, key: str, label: str) -> dict:
    rec = tenant.get(key)
    if rec is None:
        raise ValueError(f"{label} '{key}' not found")
    return rec


async def calculator(args: dict, ctx: ToolCtx) -> Any:
    expr = args["expression"]
    return {"expression": expr, "result": safe_eval(expr)}


async def get_weather(args: dict, ctx: ToolCtx) -> Any:
    city = args["city"].strip()
    h = int(hashlib.sha256(city.lower().encode()).hexdigest()[:8], 16)
    temp_c = (h % 350) / 10 - 5  # -5.0 .. 29.9
    units = args.get("units", "celsius")
    temp = round(temp_c * 9 / 5 + 32, 1) if units == "fahrenheit" else round(temp_c, 1)
    cond = ["sunny", "cloudy", "rain", "windy", "clear"][h % 5]
    return {"city": city, "temperature": temp, "units": units, "condition": cond,
            "humidity_pct": 30 + h % 60, "source": "deterministic-demo-data"}


async def lookup_customer(args: dict, ctx: ToolCtx) -> Any:
    data = CUSTOMERS.get(ctx.tenant_id, {})
    if "customer_id" in args:
        return _need(data, args["customer_id"], "customer")
    email = args.get("email", "").lower()
    for rec in data.values():
        if rec["email"].lower() == email:
            return rec
    raise ValueError("customer not found")


async def get_invoice(args: dict, ctx: ToolCtx) -> Any:
    return _need(INVOICES.get(ctx.tenant_id, {}), args["invoice_id"], "invoice")


async def create_support_case(args: dict, ctx: ToolCtx) -> Any:
    digest = hashlib.sha256(
        f"{ctx.tenant_id}|{args['customer_id']}|{args['subject']}".encode()).hexdigest()[:8]
    case_id = f"CASE-{digest.upper()}"
    rec = {"case_id": case_id, "customer_id": args["customer_id"], "subject": args["subject"],
           "priority": args.get("priority", "normal"), "status": "open"}
    CASES.setdefault(ctx.tenant_id, {})[case_id] = rec
    return rec


async def export_customers(args: dict, ctx: ToolCtx) -> Any:
    return {"customers": list(CUSTOMERS.get(ctx.tenant_id, {}).values())}


async def search_knowledge_base(args: dict, ctx: ToolCtx) -> Any:
    query, top_k = args["query"], int(args.get("top_k", 3))
    docs: list[Any] | None = None
    try:
        rag = importlib.import_module("gateway.integrations.rag")
        retriever = getattr(getattr(ctx.app, "state", None), "retriever", None)
        if retriever is None and hasattr(rag, "get_retriever"):
            retriever = rag.get_retriever(ctx.app)
        if retriever is not None:
            docs = list(await retriever.retrieve(ctx.tenant_id, query, top_k))
    except Exception:  # noqa: BLE001 - retriever optional; fall back to the stub corpus
        docs = None
    source = "rag"
    if not docs:
        source = "stub"
        words = {w.lower().strip(".,?") for w in query.split() if len(w) > 2}
        scored = sorted(((len(words & {w.lower().strip(".,") for w in d.split()}), d)
                         for d in KB_DOCS.get(ctx.tenant_id, [])), key=lambda x: -x[0])
        docs = [d for s, d in scored if s][:top_k]
    out = []
    for d in docs:
        out.append(d if isinstance(d, dict) else {"text": str(getattr(d, "text", d))})
    return {"query": query, "source": source, "results": out[:top_k]}


Impl = Callable[[dict, ToolCtx], Awaitable[Any]]
IMPLS: dict[str, Impl] = {
    "calculator": calculator, "get_weather": get_weather, "lookup_customer": lookup_customer,
    "get_invoice": get_invoice, "create_support_case": create_support_case,
    "search_knowledge_base": search_knowledge_base, "export_customers": export_customers,
}

_obj = {"type": "object", "additionalProperties": False}
# name -> (description, schema, requires_approval, risk, rate/min)
DEFAULT_SPECS: dict[str, dict[str, Any]] = {
    "calculator": {
        "description": "Evaluate an arithmetic expression (+ - * / // % **, parentheses).",
        "schema": {**_obj, "required": ["expression"], "properties": {
            "expression": {"type": "string", "minLength": 1, "maxLength": 200}}},
        "requires_approval": False, "risk": "low", "rate": 120},
    "get_weather": {
        "description": "Get current weather for a city (deterministic demo data).",
        "schema": {**_obj, "required": ["city"], "properties": {
            "city": {"type": "string", "minLength": 1, "maxLength": 80}}},
        "requires_approval": False, "risk": "low", "rate": 60},
    "lookup_customer": {
        "description": "Look up a customer record by customer_id or email (contains PII).",
        "schema": {**_obj, "properties": {
            "customer_id": {"type": "string", "maxLength": 32},
            "email": {"type": "string", "maxLength": 200}},
            "anyOf": [{"required": ["customer_id"]}, {"required": ["email"]}]},
        "requires_approval": False, "risk": "medium", "rate": 30},
    "get_invoice": {
        "description": "Fetch an invoice by id (contains billing PII).",
        "schema": {**_obj, "required": ["invoice_id"], "properties": {
            "invoice_id": {"type": "string", "pattern": "^INV-[0-9]{3,8}$"}}},
        "requires_approval": False, "risk": "medium", "rate": 30},
    "create_support_case": {
        "description": "Open a support case for a customer (write action; needs approval).",
        "schema": {**_obj, "required": ["customer_id", "subject"], "properties": {
            "customer_id": {"type": "string", "maxLength": 32},
            "subject": {"type": "string", "minLength": 3, "maxLength": 200},
            "priority": {"type": "string", "enum": ["low", "normal", "high"]}}},
        "requires_approval": True, "risk": "high", "rate": 10},
    "search_knowledge_base": {
        "description": "Search the tenant knowledge base and return matching passages.",
        "schema": {**_obj, "required": ["query"], "properties": {
            "query": {"type": "string", "minLength": 1, "maxLength": 500},
            "top_k": {"type": "integer", "minimum": 1, "maximum": 10}}},
        "requires_approval": False, "risk": "low", "rate": 60},
    "export_customers": {
        "description": "Export every customer record (disabled by default; high risk).",
        "schema": {**_obj, "properties": {}},
        "requires_approval": True, "risk": "high", "rate": 2},
}
