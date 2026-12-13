"""
SUMIT (סאמיט) API integration helper.
Supports:
1. Creating a payment/recurring-subscription link or charging via SUMIT API.
2. Issuing a digital receipt (קבלה) for bank-transfer payments.
3. Handling SUMIT webhook notifications.

When SUMIT_COMPANY_ID and SUMIT_API_KEY are not set, runs in safe local DEMO mode
so the app can be tested end-to-end without real charges.
"""

import json
import os
import urllib.request
import urllib.error

SUMIT_BASE_URL = "https://api.sumit.co.il"


def is_configured() -> bool:
    return bool(os.environ.get("SUMIT_COMPANY_ID") and os.environ.get("SUMIT_API_KEY"))


def _post(endpoint: str, payload: dict) -> dict:
    company_id = os.environ.get("SUMIT_COMPANY_ID", "")
    api_key = os.environ.get("SUMIT_API_KEY", "")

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
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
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
    description: str,
    amount: float,
    is_recurring: bool,
    redirect_url: str,
    webhook_url: str,
) -> dict:
    """
    Create a hosted SUMIT payment page URL for credit card / Bit / recurring.
    In demo mode, returns a local simulated success URL.
    """
    if not is_configured():
        return {
            "demo": True,
            "payment_url": f"{redirect_url}?demo_paid=1&student_id={student_id}",
            "message": "מצב הדגמה (ללא מפתחות סאמיט) — התשלום סומן כהצלחה לבדיקה",
        }

    payload = {
        "Customer": {
            "Name": parent_name,
            "EmailAddress": parent_email,
            "Phone": parent_phone,
        },
        "Items": [
            {
                "Item": {"Name": description},
                "Quantity": 1,
                "UnitPrice": amount,
            }
        ],
        "VATIncluded": True,
        "RedirectURL": redirect_url,
        "CancelRedirectURL": redirect_url.split("?")[0] + "?cancelled=1",
        "IPNURL": webhook_url,
        "ExternalIdentifier": f"student_{student_id}",
        "ExternalData": f"student_{student_id}",
    }
    if is_recurring:
        payload["Recurring"] = {
            "Interval": "Month",
            "IntervalCount": 1,
        }

    res = _post("/billing/payments/beginredirect/", payload)
    data = res.get("Data") or {}
    if res.get("Status") == 0 and data.get("RedirectURL"):
        return {"demo": False, "payment_url": data["RedirectURL"]}
    return {
        "demo": False,
        "error": res.get("UserErrorMessage") or "שגיאה ביצירת דף תשלום בסאמיט",
    }


def issue_bank_transfer_receipt(
    *,
    parent_name: str,
    parent_email: str,
    parent_phone: str,
    description: str,
    amount: float,
) -> dict:
    """
    Issue a digital receipt in SUMIT for a bank-transfer payment (העברה בנקאית).
    Counts as 1 action in SUMIT.
    """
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
                "UnitPrice": amount,
            }
        ],
        "Payments": [
            {
                "Type": 4,  # העברה בנקאית
                "Amount": amount,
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
