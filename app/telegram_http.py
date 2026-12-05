"""Retry only failures before a Telegram connection is established.

Never replay a request after a write/read failure or a provider response: its
side effect may already have happened. Existing HTTPX proxy/TLS settings remain.
"""
from contextlib import contextmanager
import os,time
import httpx


def request(call,*args,**kwargs):
    try:retries=max(0,min(5,int(os.getenv('TELEGRAM_CONNECT_RETRIES','3'))))
    except ValueError:retries=3
    for attempt in range(retries+1):
        try:return call(*args,**kwargs)
        except (httpx.ConnectError,httpx.ConnectTimeout):
            if attempt==retries:raise
            time.sleep(.25*(2**attempt))


@contextmanager
def stream(client,*args,**kwargs):
    # Enter the stream with connection retries, then yield exactly once.
    # Errors while reading an established stream propagate without replay.
    def open_stream():
        context=client.stream(*args,**kwargs)
        response=context.__enter__()
        return context,response
    context,response=request(open_stream)
    try:yield response
    finally:context.__exit__(None,None,None)
