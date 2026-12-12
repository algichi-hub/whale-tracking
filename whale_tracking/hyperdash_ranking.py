"""Single-request Hyperdash ranking client. No automatic retries of paid calls."""
import json
import os
import re
from urllib.request import urlopen
from .hyperdash_client import transport, quote, BudgetError

URL="https://data.hyperdash.com/v1/traders/groups/copytraders?limit=100"

def normalize(payload):
    rows=payload if isinstance(payload,list) else payload.get("data",payload.get("rows",payload.get("traders")))
    if isinstance(rows,dict):
        rows=rows.get("rows",rows.get("traders",rows.get("data")))
    if not isinstance(rows,list) or len(rows)!=100:
        raise ValueError("Expected complete Top100 response")
    result=[]
    for row in rows:
        a=str(row.get("address",row.get("wallet",""))).lower()
        if not re.fullmatch(r"0x[0-9a-f]{40}",a):
            raise ValueError("Invalid wallet address")
        result.append(dict(row,address=a))
    if len({r["address"] for r in result})!=100:
        raise ValueError("Duplicate wallets")
    if all(isinstance(r.get("rank"),int) for r in result):
        result.sort(key=lambda r:r["rank"])
        if [r["rank"] for r in result]!=list(range(1,101)):
            raise ValueError("Invalid ranking")
    return result

def fetch(approved=False, on_credits=None, max_credits=None):
    if not approved:
        raise PermissionError("Paid ranking request requires explicit approval")
    if type(max_credits) is not int or max_credits<1:
        raise BudgetError("Ranking requires an authorized credit ceiling")
    maximum=quote(URL)
    if maximum>max_credits: raise BudgetError("Ranking quote exceeds authorized ceiling")
    return normalize(transport(URL, on_credits=on_credits, max_credits=maximum))
