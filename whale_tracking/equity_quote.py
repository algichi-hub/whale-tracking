"""Bounded free quote retries and per-run canonical quote cache."""
import time,math
from datetime import datetime,timezone
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError
from .hyperdash_client import quote,quote_url
MAX_LIMIT=2500
HOUR=3600000

def split_range(start,end,segment_ms,recovery):
    # Integer arithmetic avoids rounding above the provider cap.
    span=min(segment_ms,MAX_LIMIT*HOUR*2//3 if recovery else MAX_LIMIT*HOUR)
    while start<=end:
        stop=min(end,start+span-1)
        duration=stop-start+1
        limit=max(5,(3*duration+2*HOUR-1)//(2*HOUR)) if recovery else max(1,(duration+HOUR-1)//HOUR)
        yield dict(start_time=start,end_time=stop,limit=limit)
        start=stop+1

def retry_delay(value,attempt,now=None):
    delay=2**attempt
    if value:
        try:
            if value.isdecimal():delay=max(delay,int(value))
            else:
                date=parsedate_to_datetime(value)
                delay=max(delay,(date-(now or datetime.now(timezone.utc))).total_seconds())
        except (ValueError,TypeError,OverflowError):pass
    return delay

class QuoteCache:
    def __init__(self,quoter=quote,sleep=time.sleep,clock=time.monotonic,ttl=60,pace=0.25):
        self.quoter=quoter;self.sleep=sleep;self.clock=clock;self.ttl=ttl;self.pace=pace
        self.cache={};self.last=None;self.calls=0;self.hits=0;self.retries=0
    def __call__(self,url,*,fresh=False):
        key=quote_url(url)
        old=self.cache.get(key)
        if not fresh and old and self.clock()-old[0]<self.ttl:
            self.hits+=1;return old[1]
        for attempt in range(3):
            if self.last is not None:
                pause=self.pace-(self.clock()-self.last)
                if pause>0:self.sleep(pause)
            self.last=self.clock();self.calls+=1
            try:
                value=self.quoter(url)
                self.cache[key]=(self.clock(),value)
                return value
            except HTTPError as exc:
                if exc.code not in (429,503) or attempt==2:raise
                delay=retry_delay(exc.headers.get("Retry-After") if exc.headers else None,attempt)
                # Refuse long server delays instead of retrying earlier than requested.
                if delay>30:raise
                self.retries+=1;self.sleep(delay)
    def stats(self):
        return dict(network_quotes=self.calls,cache_hits=self.hits,retries=self.retries)
