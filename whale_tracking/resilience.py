"""Retry whole idempotent acquisition attempts, never individual SQL statements."""
import time
import sys
import psycopg

DEFAULTS=dict(enabled=True,max_retries=5,initial_retry_seconds=2,max_retry_seconds=30,
              connect_timeout_seconds=15,keepalives=1,keepalives_idle=30,
              keepalives_interval=10,keepalives_count=3)

def policy(cfg=None):
    p=dict(DEFAULTS,**(cfg or {}))
    if type(p["enabled"]) is not bool or any(type(p[k]) is not int or p[k]<0 for k in DEFAULTS if k!="enabled"):
        raise ValueError("Invalid database resilience configuration")
    if p["max_retry_seconds"]<p["initial_retry_seconds"] or p["connect_timeout_seconds"]<1 or p["keepalives"] not in (0,1):
        raise ValueError("Invalid database retry or connection settings")
    return p

def transient(exc):
    if not isinstance(exc,psycopg.OperationalError): return False
    state=getattr(exc,"sqlstate",None)
    if state: return state.startswith("08") or state in ("57P01","57P02","57P03")
    # Connection failures may have no SQLSTATE; never retry known credential errors.
    message=str(exc).lower()
    return not any(x in message for x in ("password authentication","authentication failed","certificate verify","certificate verification","invalid connection","no pg_hba","role does not exist"))

def retry(operation,cfg,*,allow=True,sleep=time.sleep):
    p=policy(cfg)
    maximum=p["max_retries"] if p["enabled"] and allow else 0
    for attempt in range(maximum+1):
        try: return operation()
        except psycopg.OperationalError as exc:
            if attempt>=maximum or not transient(exc): raise
            delay=min(p["max_retry_seconds"],p["initial_retry_seconds"]*2**attempt)
            print(f"Database connection lost; recovery {attempt+1}/{maximum} in {delay}s",file=sys.stderr,flush=True)
            sleep(delay)
