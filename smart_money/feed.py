"""Upstox Market Data Feed V3 client (websocket + protobuf), no Upstox SDK needed.

Why not the official SDK? Its `uuid` dependency fails to install on newer
Python versions, and it turns off TLS certificate checks. This client keeps
certificate checks on.

Protocol (https://upstox.com/developer/api-documentation/v3/get-market-data-feed):
  1. GET /v3/feed/market-data-feed/authorize -> a one-time wss:// URL
  2. connect, send a binary JSON subscribe {"guid","method":"sub","data":{"mode":"full","instrumentKeys":[...]}}
  3. receive binary protobuf FeedResponse messages

The protobuf schema below is the serialized MarketDataFeedV3.proto descriptor
taken from upstox-python-sdk 2.32.0 (MIT licence, Copyright 2023 Upstox).
"""
from __future__ import annotations

import base64
import json
import logging
import threading
import time
import uuid

from google.protobuf import descriptor_pool, json_format, wrappers_pb2

log = logging.getLogger(__name__)

_DESCRIPTOR_B64 = (
    "ChZNYXJrZXREYXRhRmVlZFYzLnByb3RvEixjb20udXBzdG94Lm1hcmtldGRhdGFmZWVkZXJ2M3VkYXBpLnJwYy5wcm90bxoe"
    "Z29vZ2xlL3Byb3RvYnVmL3dyYXBwZXJzLnByb3RvIpMBCgRMVFBDEgsKA2x0cBgBIAEoARILCgNsdHQYAiABKAMSCwoDbHRx"
    "GAMgASgDEgoKAmNwGAQgASgBEikKA2llcBgFIAEoCzIcLmdvb2dsZS5wcm90b2J1Zi5Eb3VibGVWYWx1ZRItCgdjdHNWd2Fw"
    "GAYgASgLMhwuZ29vZ2xlLnByb3RvYnVmLkRvdWJsZVZhbHVlIlcKC01hcmtldExldmVsEkgKC2JpZEFza1F1b3RlGAEgAygL"
    "MjMuY29tLnVwc3RveC5tYXJrZXRkYXRhZmVlZGVydjN1ZGFwaS5ycGMucHJvdG8uUXVvdGUiTgoKTWFya2V0T0hMQxJACgRv"
    "aGxjGAEgAygLMjIuY29tLnVwc3RveC5tYXJrZXRkYXRhZmVlZGVydjN1ZGFwaS5ycGMucHJvdG8uT0hMQyI/CgVRdW90ZRIM"
    "CgRiaWRRGAEgASgDEgwKBGJpZFAYAiABKAESDAoEYXNrURgDIAEoAxIMCgRhc2tQGAQgASgBIlYKDE9wdGlvbkdyZWVrcxIN"
    "CgVkZWx0YRgBIAEoARINCgV0aGV0YRgCIAEoARINCgVnYW1tYRgDIAEoARIMCgR2ZWdhGAQgASgBEgsKA3JobxgFIAEoASJp"
    "CgRPSExDEhAKCGludGVydmFsGAEgASgJEgwKBG9wZW4YAiABKAESDAoEaGlnaBgDIAEoARILCgNsb3cYBCABKAESDQoFY2xv"
    "c2UYBSABKAESCwoDdm9sGAYgASgDEgoKAnRzGAcgASgDIukDCg5NYXJrZXRGdWxsRmVlZBJACgRsdHBjGAEgASgLMjIuY29t"
    "LnVwc3RveC5tYXJrZXRkYXRhZmVlZGVydjN1ZGFwaS5ycGMucHJvdG8uTFRQQxJOCgttYXJrZXRMZXZlbBgCIAEoCzI5LmNv"
    "bS51cHN0b3gubWFya2V0ZGF0YWZlZWRlcnYzdWRhcGkucnBjLnByb3RvLk1hcmtldExldmVsElAKDG9wdGlvbkdyZWVrcxgD"
    "IAEoCzI6LmNvbS51cHN0b3gubWFya2V0ZGF0YWZlZWRlcnYzdWRhcGkucnBjLnByb3RvLk9wdGlvbkdyZWVrcxJMCgptYXJr"
    "ZXRPSExDGAQgASgLMjguY29tLnVwc3RveC5tYXJrZXRkYXRhZmVlZGVydjN1ZGFwaS5ycGMucHJvdG8uTWFya2V0T0hMQxIL"
    "CgNhdHAYBSABKAESCwoDdnR0GAYgASgDEgoKAm9pGAcgASgBEgoKAml2GAggASgBEgsKA3RicRgJIAEoARILCgN0c3EYCiAB"
    "KAESCwoDaWVwGAsgASgBEgoKAnJwGAwgASgBEgsKA2llcRgNIAEoAxIQCghpaXFUb3RhbBgOIAEoAxIMCgRpaXFNGA8gASgD"
    "EhMKC2Nhc0VsaWdpYmxlGBAgASgIIp8BCg1JbmRleEZ1bGxGZWVkEkAKBGx0cGMYASABKAsyMi5jb20udXBzdG94Lm1hcmtl"
    "dGRhdGFmZWVkZXJ2M3VkYXBpLnJwYy5wcm90by5MVFBDEkwKCm1hcmtldE9ITEMYAiABKAsyOC5jb20udXBzdG94Lm1hcmtl"
    "dGRhdGFmZWVkZXJ2M3VkYXBpLnJwYy5wcm90by5NYXJrZXRPSExDIr0BCghGdWxsRmVlZBJQCghtYXJrZXRGRhgBIAEoCzI8"
    "LmNvbS51cHN0b3gubWFya2V0ZGF0YWZlZWRlcnYzdWRhcGkucnBjLnByb3RvLk1hcmtldEZ1bGxGZWVkSAASTgoHaW5kZXhG"
    "RhgCIAEoCzI7LmNvbS51cHN0b3gubWFya2V0ZGF0YWZlZWRlcnYzdWRhcGkucnBjLnByb3RvLkluZGV4RnVsbEZlZWRIAEIP"
    "Cg1GdWxsRmVlZFVuaW9uIpgCChRGaXJzdExldmVsV2l0aEdyZWVrcxJACgRsdHBjGAEgASgLMjIuY29tLnVwc3RveC5tYXJr"
    "ZXRkYXRhZmVlZGVydjN1ZGFwaS5ycGMucHJvdG8uTFRQQxJHCgpmaXJzdERlcHRoGAIgASgLMjMuY29tLnVwc3RveC5tYXJr"
    "ZXRkYXRhZmVlZGVydjN1ZGFwaS5ycGMucHJvdG8uUXVvdGUSUAoMb3B0aW9uR3JlZWtzGAMgASgLMjouY29tLnVwc3RveC5t"
    "YXJrZXRkYXRhZmVlZGVydjN1ZGFwaS5ycGMucHJvdG8uT3B0aW9uR3JlZWtzEgsKA3Z0dBgEIAEoAxIKCgJvaRgFIAEoARIK"
    "CgJpdhgGIAEoASLXAgoERmVlZBJCCgRsdHBjGAEgASgLMjIuY29tLnVwc3RveC5tYXJrZXRkYXRhZmVlZGVydjN1ZGFwaS5y"
    "cGMucHJvdG8uTFRQQ0gAEkoKCGZ1bGxGZWVkGAIgASgLMjYuY29tLnVwc3RveC5tYXJrZXRkYXRhZmVlZGVydjN1ZGFwaS5y"
    "cGMucHJvdG8uRnVsbEZlZWRIABJiChRmaXJzdExldmVsV2l0aEdyZWVrcxgDIAEoCzJCLmNvbS51cHN0b3gubWFya2V0ZGF0"
    "YWZlZWRlcnYzdWRhcGkucnBjLnByb3RvLkZpcnN0TGV2ZWxXaXRoR3JlZWtzSAASTgoLcmVxdWVzdE1vZGUYBCABKA4yOS5j"
    "b20udXBzdG94Lm1hcmtldGRhdGFmZWVkZXJ2M3VkYXBpLnJwYy5wcm90by5SZXF1ZXN0TW9kZUILCglGZWVkVW5pb24iMQoK"
    "U3RhdHVzSW5mbxIOCgZzdGF0dXMYASABKAkSEwoLdXBkYXRlZFRpbWUYAiABKAMiiwcKCk1hcmtldEluZm8SYgoNc2VnbWVu"
    "dFN0YXR1cxgBIAMoCzJLLmNvbS51cHN0b3gubWFya2V0ZGF0YWZlZWRlcnYzdWRhcGkucnBjLnByb3RvLk1hcmtldEluZm8u"
    "U2VnbWVudFN0YXR1c0VudHJ5EmYKD2Nhc01hcmtldFN0YXR1cxgCIAMoCzJNLmNvbS51cHN0b3gubWFya2V0ZGF0YWZlZWRl"
    "cnYzdWRhcGkucnBjLnByb3RvLk1hcmtldEluZm8uQ2FzTWFya2V0U3RhdHVzRW50cnkScAoUcHJlT3BlblNlc3Npb25TdGF0"
    "dXMYAyADKAsyUi5jb20udXBzdG94Lm1hcmtldGRhdGFmZWVkZXJ2M3VkYXBpLnJwYy5wcm90by5NYXJrZXRJbmZvLlByZU9w"
    "ZW5TZXNzaW9uU3RhdHVzRW50cnkSbgoTZXhwaXJpbmdJbmRleFN0YXR1cxgEIAMoCzJRLmNvbS51cHN0b3gubWFya2V0ZGF0"
    "YWZlZWRlcnYzdWRhcGkucnBjLnByb3RvLk1hcmtldEluZm8uRXhwaXJpbmdJbmRleFN0YXR1c0VudHJ5GnAKElNlZ21lbnRT"
    "dGF0dXNFbnRyeRILCgNrZXkYASABKAkSSQoFdmFsdWUYAiABKA4yOi5jb20udXBzdG94Lm1hcmtldGRhdGFmZWVkZXJ2M3Vk"
    "YXBpLnJwYy5wcm90by5NYXJrZXRTdGF0dXM6AjgBGnAKFENhc01hcmtldFN0YXR1c0VudHJ5EgsKA2tleRgBIAEoCRJHCgV2"
    "YWx1ZRgCIAEoCzI4LmNvbS51cHN0b3gubWFya2V0ZGF0YWZlZWRlcnYzdWRhcGkucnBjLnByb3RvLlN0YXR1c0luZm86AjgB"
    "GnUKGVByZU9wZW5TZXNzaW9uU3RhdHVzRW50cnkSCwoDa2V5GAEgASgJEkcKBXZhbHVlGAIgASgLMjguY29tLnVwc3RveC5t"
    "YXJrZXRkYXRhZmVlZGVydjN1ZGFwaS5ycGMucHJvdG8uU3RhdHVzSW5mbzoCOAEadAoYRXhwaXJpbmdJbmRleFN0YXR1c0Vu"
    "dHJ5EgsKA2tleRgBIAEoCRJHCgV2YWx1ZRgCIAEoCzI4LmNvbS51cHN0b3gubWFya2V0ZGF0YWZlZWRlcnYzdWRhcGkucnBj"
    "LnByb3RvLlN0YXR1c0luZm86AjgBIukCCgxGZWVkUmVzcG9uc2USQAoEdHlwZRgBIAEoDjIyLmNvbS51cHN0b3gubWFya2V0"
    "ZGF0YWZlZWRlcnYzdWRhcGkucnBjLnByb3RvLlR5cGUSVAoFZmVlZHMYAiADKAsyRS5jb20udXBzdG94Lm1hcmtldGRhdGFm"
    "ZWVkZXJ2M3VkYXBpLnJwYy5wcm90by5GZWVkUmVzcG9uc2UuRmVlZHNFbnRyeRIRCgljdXJyZW50VHMYAyABKAMSTAoKbWFy"
    "a2V0SW5mbxgEIAEoCzI4LmNvbS51cHN0b3gubWFya2V0ZGF0YWZlZWRlcnYzdWRhcGkucnBjLnByb3RvLk1hcmtldEluZm8a"
    "YAoKRmVlZHNFbnRyeRILCgNrZXkYASABKAkSQQoFdmFsdWUYAiABKAsyMi5jb20udXBzdG94Lm1hcmtldGRhdGFmZWVkZXJ2"
    "M3VkYXBpLnJwYy5wcm90by5GZWVkOgI4ASo4CgRUeXBlEhAKDGluaXRpYWxfZmVlZBAAEg0KCWxpdmVfZmVlZBABEg8KC21h"
    "cmtldF9pbmZvEAIqRQoLUmVxdWVzdE1vZGUSCAoEbHRwYxAAEgsKB2Z1bGxfZDUQARIRCg1vcHRpb25fZ3JlZWtzEAISDAoI"
    "ZnVsbF9kMzAQAyp7CgxNYXJrZXRTdGF0dXMSEgoOUFJFX09QRU5fU1RBUlQQABIQCgxQUkVfT1BFTl9FTkQQARIPCgtOT1JN"
    "QUxfT1BFThACEhAKDE5PUk1BTF9DTE9TRRADEhEKDUNMT1NJTkdfU1RBUlQQBBIPCgtDTE9TSU5HX0VORBAFYgZwcm90bzM="
)

_FeedResponse = None


def feed_response_class():
    """Build the FeedResponse message class in a private descriptor pool (works on protobuf 3.20+ to 7.x)."""
    global _FeedResponse
    if _FeedResponse is not None:
        return _FeedResponse
    pool = descriptor_pool.DescriptorPool()
    pool.AddSerializedFile(wrappers_pb2.DESCRIPTOR.serialized_pb)
    pool.AddSerializedFile(base64.b64decode(_DESCRIPTOR_B64))
    desc = pool.FindMessageTypeByName("com.upstox.marketdatafeederv3udapi.rpc.proto.FeedResponse")
    try:
        from google.protobuf.message_factory import GetMessageClass
        _FeedResponse = GetMessageClass(desc)
    except ImportError:  # protobuf < 4.21
        from google.protobuf import message_factory
        _FeedResponse = message_factory.MessageFactory(pool).GetPrototype(desc)
    return _FeedResponse


def decode(buffer: bytes) -> dict:
    msg = feed_response_class().FromString(buffer)
    return json_format.MessageToDict(msg)


def subscribe_request(keys: list[str], mode: str = "full", method: str = "sub") -> bytes:
    return json.dumps({"guid": uuid.uuid4().hex, "method": method,
                       "data": {"mode": mode, "instrumentKeys": keys}}).encode("utf-8")


class FeedClient:
    """Keeps a websocket open, re-authorizes and reconnects with back-off, calls on_message(dict)."""

    def __init__(self, client, keys: list[str], on_message, mode: str = "full"):
        self.client = client          # UpstoxClient (for the authorize call)
        self.keys = keys
        self.on_message = on_message
        self.mode = mode
        self._stop = threading.Event()
        self.ws = None
        self.connected = False
        self.last_error = None

    def _authorized_url(self) -> str:
        data = self.client.get("/v3/feed/market-data-feed/authorize").get("data") or {}
        url = data.get("authorized_redirect_uri") or data.get("authorizedRedirectUri")
        if not url:
            raise RuntimeError("Upstox feed authorize returned no URL")
        return url

    def start(self) -> threading.Thread:
        t = threading.Thread(target=self._run, daemon=True, name="upstox-feed")
        t.start()
        return t

    def stop(self) -> None:
        self._stop.set()
        try:
            if self.ws:
                self.ws.close()
        except Exception:  # noqa: BLE001
            pass

    def _run(self) -> None:
        import websocket  # pip install websocket-client
        delay = 2
        while not self._stop.is_set():
            try:
                url = self._authorized_url()
            except Exception as exc:  # noqa: BLE001
                self.last_error = str(exc)
                log.warning("Feed authorize failed: %s (retry in %ss)", exc, delay)
                self._stop.wait(delay)
                delay = min(delay * 2, 60)
                continue

            def on_open(ws):
                self.connected = True
                log.info("Upstox feed connected; subscribing %d instruments", len(self.keys))
                for i in range(0, len(self.keys), 100):
                    ws.send(subscribe_request(self.keys[i:i + 100], self.mode), opcode=websocket.ABNF.OPCODE_BINARY)

            def on_message(ws, message):
                if isinstance(message, (bytes, bytearray)):
                    try:
                        self.on_message(decode(bytes(message)))
                    except Exception as exc:  # noqa: BLE001
                        log.debug("Could not process a feed message: %s", exc)

            def on_error(ws, err):
                self.last_error = str(err)
                log.warning("Feed error: %s", err)

            def on_close(ws, code, reason):
                self.connected = False
                log.warning("Feed closed (%s %s)", code, reason)

            self.ws = websocket.WebSocketApp(url, on_open=on_open, on_message=on_message,
                                             on_error=on_error, on_close=on_close)
            started = time.time()
            self.ws.run_forever(ping_interval=20, ping_timeout=10)
            if self._stop.is_set():
                break
            if time.time() - started > 60:
                delay = 2
            log.info("Reconnecting to the feed in %ss", delay)
            self._stop.wait(delay)
            delay = min(delay * 2, 60)
