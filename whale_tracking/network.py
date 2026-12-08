"""Conservative process-local REST budget and bounded retries."""
import time
import json
from collections import deque
from math import ceil
from urllib.error import HTTPError, URLError
from email.utils import parsedate_to_datetime
from urllib.request import Request, urlopen

class RateLimiter:
    def __init__(self,budget=900,retries=5,base_delay=15,clock=None,sleep=None):
        if type(budget) is not int or not 120<=budget<=1200: raise ValueError("budget must be 120..1200")
        if type(retries) is not int or not 0<=retries<=10 or not 1<=base_delay<=120: raise ValueError("Invalid retry settings")
        self.budget=budget; self.retries=retries; self.base_delay=base_delay
        self.clock=clock or time.monotonic; self.sleep=sleep or time.sleep
        self.history=deque(); self.used=0; self.cooldown=0
        self.requests=0; self.retry_count=0; self.wait_seconds=0
    def wait(self,seconds):
        if seconds>0: self.wait_seconds+=seconds; self.sleep(seconds)
    def acquire(self,weight):
        if weight>self.budget: raise ValueError("Request exceeds rate budget")
        while True:
            now=self.clock()
            while self.history and now-self.history[0][0]>=60:
                self.used-=self.history.popleft()[1]
            delay=max(0,self.cooldown-now)
            if self.used+weight>self.budget: delay=max(delay,60-(now-self.history[0][0])+.01)
            if delay<=0: break
            self.wait(delay)
        self.history.append((self.clock(),weight)); self.used+=weight; self.requests+=1
    def defer(self,seconds):
        self.cooldown=max(self.cooldown,self.clock()+seconds)

def estimate_weight(payload):
    kind=payload["type"]
    if kind=="clearinghouseState": return 2
    if kind=="userFillsByTime": return 120
    if kind=="candleSnapshot": return 20+ceil(5000/60)
    if kind=="portfolio": return 20
    raise ValueError("Unsupported REST endpoint: "+kind)

def retry_after(headers):
    value=headers.get("Retry-After") if headers else None
    if not value: return 0
    try: return max(0,float(value))
    except ValueError:
        try: return max(0,parsedate_to_datetime(value).timestamp()-time.time())
        except (ValueError,TypeError,OverflowError): return 0

def request_json(payload,limiter,opener=None):
    opener=opener or urlopen
    weight=estimate_weight(payload)
    req=Request("https://api.hyperliquid.xyz/info",data=json.dumps(payload).encode(),headers={"Content-Type":"application/json"})
    for attempt in range(limiter.retries+1):
        limiter.acquire(weight)
        try:
            with opener(req,timeout=30) as response: return json.load(response)
        except HTTPError as exc:
            if exc.code not in (408,429,500,502,503,504): raise
            delay=max(limiter.base_delay*2**attempt,retry_after(exc.headers))
            if exc.code==429: delay=max(delay,60)
            limiter.defer(delay)
            if attempt==limiter.retries: raise
        except (URLError,TimeoutError,ConnectionError):
            limiter.defer(limiter.base_delay*2**attempt)
            if attempt==limiter.retries: raise
        limiter.retry_count+=1
