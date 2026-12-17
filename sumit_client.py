"""
SUMIT (סאמיט) API integration helper — verified against SUMIT OpenAPI specification.
Supports:
1. Hosted payment redirect (/billing/payments/beginredirect/) with card saving on Customer.
2. Payment verification (/billing/payments/get/).
3. Automated monthly recurring subscription (/billing/recurring/charge/) anchored on the 1st of the month
   and automatically ending after July (end of Capoeira school year).
4. Cancelling a recurring subscription (/billing/recurring/cancel/).
5. Issuing a digital receipt (/accounting/documents/create/) for bank-transfer payments.

When SUMIT_COMPANY_ID and SUMIT_API_KEY are not set, runs in safe local DEMO mode.
"""

import datetime
import json
import os
import urllib.error
import urllib.request

SUMIT_BASE_URL = "https://api.sumit.co.il"


def is_configured() -> bool:
    return bool(os.environ.get("SUMIT_COMPANY_ID") and os.environ.get("SUMIT_API_KEY"))


def compute_recurring_schedule(today: datetime.date, offset_months: int = 1):
    """
    Calculate (date_start_iso, recurrence_count) for monthly charges on the 1st of each month,
    ending automatically in July of the current school year (Sep–Jul).
    - offset_months=1: today's payment covers current month; recurring starts 1st of NEXT month.
    - offset_months=2: parent already paid current month (e.g. bank transfer); today's payment covers
      NEXT month, and recurring starts 1st of the month AFTER next.
    """
    total_m = (today.year * 12 + (today.month - 1)) + offset_months
    start_year = total_m // 12
    start_month = (total_m % 12) + 1
    date_start = f"{start_year:04d}-{start_month:02d}-01"

    end_year = today.year if today.month <= 7 else today.year + 1
    end_month = 7
    recurrence = (end_year * 12 + end_month) - (start_year * 12 + start_month) + 1
    return date_start, max(0, recurrence)


def _post(endpoint: str, payload: dict) -> dict:
    company_id = os.environ.get("SUMIT_COMPANY_ID", "").strip()
    api_key = os.environ.get("SUMIT_API_KEY", "").strip()

    body = {
        "Credentials": {
            "CompanyID": int(company_id) if company_id.isdigit() else company_id,
            "APIKey": api_key,
        },
        **payload,
    }
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        f"{SUMIT_BASE_URL}{endpoint}",
        data=data,
        headers={
            "Content-Type": "application/json",
            "Content-Language": "he",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        return {"Status": 1, "UserErrorMessage": f"HTTP {exc.code}: {err_body}"}
    except Exception as exc:
        return {"Status": 1, "UserErrorMessage": str(exc)}


def create_payment_page(
    *,
    student_id: int,
    parent_name: str,
    parent_email: str,
    parent_phone: str,
    description: str = "",
    amount: float = 0,
    items: list = None,
    is_recurring: bool,
    redirect_url: str,
    webhook_url: str = "",
    student_ids_csv: str = "",
) -> dict:
    """
    Create a hosted SUMIT payment page URL (supports single item or multiple sibling items).
    When PreventSavingPaymentMethod is False (for recurring monthly plans),
    SUMIT saves the credit card as the active payment method on the Customer
    so we can schedule the monthly recurring subscription starting on the 1st.
    """
    ids_param = student_ids_csv or str(student_id)
    if not is_configured():
        base_redirect = redirect_url.split("?")[0]
        return {
            "demo": True,
            "payment_url": f"{base_redirect}?demo_paid=1&student_ids={ids_param}",
            "message": "מצב הדגמה (ללא מפתחות סאמיט) — התשלום והוראת הקבע סומנו כהצלחה לבדיקה",
        }

    line_items = items if items else [{"description": description, "amount": amount}]
    sumit_items = [
        {
            "Item": {"Name": it["description"]},
            "Quantity": 1,
            "UnitPrice": float(it["amount"]),
        }
        for it in line_items
    ]

    cancel_url = redirect_url.split("?")[0] + "?cancelled=1"
    payload = {
        "Customer": {
            "Name": parent_name,
            "EmailAddress": parent_email,
            "Phone": parent_phone,
            "SearchMode": 0,  # Automatic customer matching/creation
        },
        "Items": sumit_items,
        "VATIncluded": True,
        "RedirectURL": redirect_url,
        "CancelRedirectURL": cancel_url,
        "ExternalIdentifier": f"students_{ids_param}",
        "ExpirationHours": 240,
        "UpdateCustomerOnSuccess": True,
        "PreventSavingPaymentMethod": not is_recurring,
    }
    if is_recurring:
        payload["MaximumPayments"] = 1

    res = _post("/billing/payments/beginredirect/", payload)
    data = res.get("Data") or {}
    if res.get("Status") == 0 and data.get("RedirectURL"):
        return {"demo": False, "payment_url": data["RedirectURL"]}
    return {
        "demo": False,
        "error": res.get("UserErrorMessage") or "שגיאה ביצירת דף תשלום בסאמיט",
    }


def get_payment(payment_id: int) -> dict:
    """Fetch verified payment details from SUMIT by PaymentID."""
    if not is_configured():
        return {"ValidPayment": True, "CustomerID": 0}
    res = _post("/billing/payments/get/", {"PaymentID": int(payment_id)})
    if res.get("Status") == 0 and res.get("Data"):
        return res["Data"].get("Payment") or {}
    return {}


def create_recurring_subscription(
    *,
    customer_id: int,
    description: str = "",
    amount: float = 0,
    items: list = None,
    date_start: str,
    recurrence: int,
) -> dict:
    """
    Create monthly recurring charge(s) (הוראת קבע) in SUMIT using the customer's
    saved active payment method, starting on date_start (YYYY-MM-01) for `recurrence` months
    (automatically ending in July). Supports single or multiple sibling items.
    """
    if recurrence <= 0:
        return {"ok": True, "skipped": True, "reason": "No remaining months until July"}

    line_items = items if items else [{"description": description, "amount": amount}]
    if not is_configured():
        return {
            "ok": True,
            "demo": True,
            "recurring_id": "DEMO-REC-1",
            "recurring_ids": [f"DEMO-REC-{i+1}" for i in range(len(line_items))],
        }

    sumit_rec_items = [
        {
            "Item": {
                "Name": it["description"],
                "Duration_Months": 1,
                "Duration_Days": 0,
            },
            "Quantity": 1,
            "UnitPrice": float(it["amount"]),
            "Date_Start": date_start,
            "Duration_Months": 1,
            "Duration_Days": 0,
            "Recurrence": int(recurrence),
            "Description": it["description"],
        }
        for it in line_items
    ]

    payload = {
        "Customer": {
            "ID": int(customer_id),
        },
        "Items": sumit_rec_items,
        "VATIncluded": True,
        "OnlyDocument": False,
        "UpdateCustomerByEmail": True,
        "UpdateCustomerByEmail_AttachDocument": True,
    }
    res = _post("/billing/recurring/charge/", payload)
    data = res.get("Data") or {}
    if res.get("Status") == 0:
        rec_ids = [str(x) for x in (data.get("RecurringCustomerItemIDs") or [])]
        return {
            "ok": True,
            "recurring_id": rec_ids[0] if rec_ids else "",
            "recurring_ids": rec_ids,
            "customer_id": str(data.get("CustomerID") or customer_id),
        }
    return {
        "ok": False,
        "error": res.get("UserErrorMessage") or "שגיאה בהקמת הוראת קבע בסאמיט",
    }


def cancel_recurring_subscription(*, customer_id: int, recurring_item_id: int) -> dict:
    """Cancel an active recurring item in SUMIT when a student leaves."""
    if not is_configured():
        return {"ok": True, "demo": True}
    res = _post(
        "/billing/recurring/cancel/",
        {
            "Customer": {"ID": int(customer_id)},
            "RecurringCustomerItemID": int(recurring_item_id),
        },
    )
    if res.get("Status") == 0:
        return {"ok": True}
    return {"ok": False, "error": res.get("UserErrorMessage") or "שגיאה בביטול הוראת קבע בסאמיט"}


def issue_bank_transfer_receipt(
    *,
    parent_name: str,
    parent_email: str,
    parent_phone: str,
    description: str,
    amount: float,
) -> dict:
    """Issue a digital receipt in SUMIT for a bank-transfer payment."""
    if not is_configured():
        return {
            "demo": True,
            "receipt_number": "DEMO-1001",
            "message": "קבלה הופקה במצב הדגמה (יש להגדיר מפתחות סאמיט להפקה אמיתית)",
        }

    payload = {
        "Details": {
            "Customer": {
                "Name": parent_name,
                "EmailAddress": parent_email,
                "Phone": parent_phone,
            },
            "SendByEmail": {"Original": True},
            "Type": 320,  # קבלה
        },
        "Items": [
            {
                "Item": {"Name": description},
                "Quantity": 1,
                "UnitPrice": float(amount),
            }
        ],
        "Payments": [
            {
                "Type": 4,  # העברה בנקאית
                "Amount": float(amount),
            }
        ],
        "VATIncluded": True,
    }
    res = _post("/accounting/documents/create/", payload)
    data = res.get("Data") or {}
    if res.get("Status") == 0:
        return {
            "demo": False,
            "receipt_number": str(data.get("DocumentNumber", "")),
            "document_url": data.get("DocumentDownloadURL", ""),
        }
    return {
        "demo": False,
        "error": res.get("UserErrorMessage") or "שגיאה בהפקת קבלה בסאמיט",
    }
