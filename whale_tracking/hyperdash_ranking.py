"""Single-request Hyperdash ranking client. No automatic retries of paid calls."""
import json
import os
import re
from urllib.request import Request, urlopen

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

def fetch(approved=False, on_credits=None):
    if not approved:
        raise PermissionError("Paid ranking request requires explicit approval")
    key=os.environ.get("HYPERDASH_API_KEY")
    if not key:
        raise RuntimeError("HYPERDASH_API_KEY is required")
    req=Request(URL,headers={"Authorization":"Bearer "+key,"Accept":"application/json"})
    with urlopen(req,timeout=30) as response:
        charged=response.headers.get("X-Credits-Charged")
        if on_credits is not None:
            on_credits(int(charged) if charged and charged.isdecimal() else None)
        return normalize(json.load(response))
