"""Paid Hyperdash transport and resumable page cache. No automatic retries."""
import hashlib
import json
import os
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen, HTTPRedirectHandler, build_opener

BASE = "https://data.hyperdash.com"
# Only verified routes; add new routes with their acquisition adapters.
ROUTES = {
    "copytraders": "/v1/traders/groups/copytraders",
    "equity_history": "/v1/accounts/{address}/account-value",
    "completed_trades": "/v1/accounts/{address}/trades",
    "l1_actions": "/v1/accounts/{address}/l1-actions",
}
class BudgetError(RuntimeError): pass
class Incomplete(RuntimeError): pass

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def request_spec(endpoint, address=None, params=None):
    path = ROUTES[endpoint]
    if "{address}" in path:
        if not isinstance(address,str) or not re.fullmatch(r"0x[0-9a-fA-F]{40}",address):
            raise ValueError("Invalid address")
        path = path.format(address=address.lower())
    elif address is not None:
        raise ValueError("Unexpected wallet")
    params = dict(params or {})
    if any(not isinstance(k,str) or not isinstance(v,(str,int,bool)) for k,v in params.items()):
        raise ValueError("Invalid query parameters")
    query = urlencode(sorted(params.items()))
    url = BASE+path+("?" + query if query else "")
    return url, hashlib.sha256(url.encode()).hexdigest()

def transport(url, *, opener=None, on_credits=None):
    if not url.startswith(BASE+"/v1/"):
        raise ValueError("Untrusted API URL")
    key = os.environ.get("HYPERDASH_API_KEY")
    if not key:
        raise RuntimeError("HYPERDASH_API_KEY is required")
    req = Request(url, headers={"Authorization":"Bearer "+key,"Accept":"application/json"})
    with (opener or build_opener(NoRedirect()).open)(req,timeout=30) as resp:
        value = resp.headers.get("X-Credits-Charged")
        credits = int(value) if value and value.isdecimal() else None
        if on_credits:
            on_credits(credits)
        payload = json.load(resp)
    if not isinstance(payload,(dict,list)) or isinstance(payload,dict) and (payload.get("error") or payload.get("success") is False):
        raise ValueError("Invalid Hyperdash response")
    return payload

def plan(endpoints, addresses, estimates, max_requests=60):
    if max_requests<1: raise ValueError("Invalid request cap")
    requests=[]
    for endpoint in dict.fromkeys(endpoints):
        for wallet in dict.fromkeys(addresses if "{address}" in ROUTES[endpoint] else [None]):
            _,digest=request_spec(endpoint,wallet)
            cost=estimates.get(endpoint)
            if type(cost) is not int or cost<1: cost=None
            requests.append({"endpoint":endpoint,"address":wallet,"estimate":cost,"identity":digest})
    known=all(r["estimate"] is not None for r in requests)
    return {"requests":requests,"initial_requests":len(requests),"estimated_credits":sum(r["estimate"] for r in requests) if known else None,
            "within_request_cap":len(requests)<=max_requests,"network_calls":0,"pagination_included":False}

class PaidClient:
    """Store must expose NeonStore.db (autocommit) and .json.
    Each page is its own durable reservation and cache entry.
    A crashed or ambiguous request requires manual reconciliation.
    """
    def __init__(self,store,*,approved=False,max_requests=60,max_pages=5,fetch=transport,stop_on_unknown_cost=True):
        if max_requests<1 or max_pages<1: raise ValueError("Invalid limits")
        self.store=store
        self.db=store.db
        self.approved=approved
        self.max_requests=max_requests
        self.max_pages=max_pages
        self.fetch=fetch
        self.stop_on_unknown_cost=stop_on_unknown_cost
        self.requests=0
        self.halted=False

    def page(self,endpoint,address=None,params=None,*,estimate=None,ttl_seconds=86400):
        url,digest=request_spec(endpoint,address,params)
        if ttl_seconds<0: raise ValueError("Invalid TTL")
        db=self.db
        # Serialize budget reservation with other premium clients, not the HTTP call.
        with db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(426092)")
            row=db.execute("""SELECT response FROM whale.api_requests
                WHERE provider='hyperdash' AND endpoint=%s AND request_hash=%s
                AND status='success' AND response IS NOT NULL AND expires_at>now()
                ORDER BY id DESC LIMIT 1""",(endpoint,digest)).fetchone()
            if row: return row[0]
            if not self.approved or self.halted or self.requests>=self.max_requests:
                raise BudgetError("Paid acquisition not authorized or limit reached")
            if type(estimate) is not int or estimate<1:
                raise BudgetError("Explicit positive credit estimate required")
            policy=db.execute("SELECT paid_enabled,monthly_credit_cap FROM whale.api_policy WHERE provider='hyperdash' FOR UPDATE").fetchone()
            if not policy or not policy[0] or policy[1] is None:
                raise BudgetError("Paid API disabled")
            unresolved=db.execute("""SELECT EXISTS(SELECT 1 FROM whale.api_requests
                WHERE provider='hyperdash' AND (status='planned' OR
                (status='error' AND request_hash=%s) OR
                (status='success' AND credits_actual IS NULL AND endpoint<>'copytraders'
                 AND requested_at>=date_trunc('month',now()))))""",(digest,)).fetchone()[0]
            if unresolved: raise BudgetError("Unreconciled paid request")
            used=db.execute("""SELECT coalesce(sum(coalesce(credits_actual,credits_estimated)),0)
                FROM whale.api_requests WHERE provider='hyperdash' AND requested_at>=date_trunc('month',now())
                AND status IN ('planned','success','error')""").fetchone()[0]
            if used+estimate>policy[1]: raise BudgetError("Monthly credit cap")
            rid=db.execute("""INSERT INTO whale.api_requests
                (provider,endpoint,request_hash,params,status,approved_at,credits_estimated)
                VALUES ('hyperdash',%s,%s,%s,'planned',now(),%s) RETURNING id""",
                (endpoint,digest,self.store.json({"address":address,"query":params or {}}),estimate)).fetchone()[0]
        self.requests+=1
        charged=None
        def record(value):
            nonlocal charged
            charged=value
        try:
            payload=self.fetch(url,on_credits=record)
            db.execute("""UPDATE whale.api_requests SET status='success',response=%s,credits_actual=%s,
                expires_at=now()+%s*interval '1 second' WHERE id=%s""",
                (self.store.json(payload),charged,ttl_seconds,rid))
        except BaseException:
            self.halted=True
            # Keep planned if database update fails; never automatically resend.
            try: db.execute("UPDATE whale.api_requests SET status='error',credits_actual=%s WHERE id=%s",(charged,rid))
            except Exception: pass
            raise
        if (charged is None and self.stop_on_unknown_cost) or (charged is not None and charged>estimate):
            self.halted=True
        return payload

    def pages(self,endpoint,address=None,params=None,*,estimate=None,ttl_seconds=86400):
        """Yield pages; cached pages form a resumable cursor checkpoint.
        Raises Incomplete rather than silently truncating.
        """
        query=dict(params or {})
        seen=set()
        for _ in range(self.max_pages):
            payload=self.page(endpoint,address,query,estimate=estimate,ttl_seconds=ttl_seconds)
            yield payload
            if isinstance(payload,list): return
            cursor=payload.get("next_cursor")
            if cursor is None and isinstance(payload.get("meta"),dict):
                cursor=payload["meta"].get("next_cursor")
            if not cursor: return
            if not isinstance(cursor,str) or cursor in seen:
                raise Incomplete("Invalid or repeated cursor")
            seen.add(cursor)
            query={**query,"cursor":cursor}
        raise Incomplete("Page cap reached; acquisition incomplete")
