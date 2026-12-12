"""Experimental, read-only Tuya Pulsar consumer. No lock commands here."""

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
import ssl
import threading
import time
from dataclasses import dataclass

_LOGGER = logging.getLogger(__name__)

# Only centers explicitly documented for the native Pulsar SDK.
BROKERS = {
    "eu": "mqe.tuyaeu.com",
    "us": "mqe.tuyaus.com",
    "cn": "mqe.tuyacn.com",
    "in": "mqe.tuyain.com",
    "sg": "mqe-sg.iotbing.com",
}
MAX_MESSAGE_BYTES = 128 * 1024
# Reject delayed backlogs as live state. REST is used to resynchronize.
MAX_EVENT_DELAY = 120


@dataclass(frozen=True)
class PushEvent:
    device_id: str
    timestamp: float
    kind: str
    value: bool | None = None


def _json_object(raw):
    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("Duplicate JSON key")
            obj[key] = value
        return obj

    def invalid_constant(_value):
        raise ValueError("Invalid JSON number")

    result = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid_constant)
    if not isinstance(result, dict):
        raise ValueError("Expected JSON object")
    return result


def decode_message(raw: bytes, mode: str, secret: str):
    """Verify documented Tuya signature and authenticated AES-GCM framing.

    Source: developer.tuya.com/en/docs/iot/sign?id=Kavqdhsoc03yr and
    github.com/tuya/tuya-pulsar-sdk-python/blob/main/message_util.py.
    No unauthenticated/ECB fallback.
    """
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if mode != "aes_gcm" or len(raw) > MAX_MESSAGE_BYTES:
        raise ValueError("Unsupported message encryption or size")
    obj = _json_object(raw)
    if not {"data", "encryptVersion", "protocol", "pv", "sign", "t"} <= obj.keys():
        raise ValueError("Unexpected message envelope")
    if any(type(value) not in (str, int) for value in obj.values()):
        raise ValueError("Unsupported message envelope field")
    if (obj["encryptVersion"] != "v2" or obj["pv"] != "2.0"
            or type(obj["protocol"]) is not int or type(obj["t"]) is not int
            or not isinstance(obj["data"], str) or not isinstance(obj["sign"], str)
            or not re.fullmatch(r"[0-9a-f]{32}", obj["sign"])):
        raise ValueError("Invalid message envelope")
    signed = "||".join(f"{key}={obj[key]}" for key in sorted(obj) if key != "sign" and obj[key] != "")
    expected = hashlib.md5(f"{signed}||{secret}".encode()).hexdigest()
    if not hmac.compare_digest(expected, obj["sign"]):
        raise ValueError("Invalid Tuya message signature")
    ciphertext = base64.b64decode(obj["data"], validate=True)
    key = secret[8:24].encode()
    if len(key) != 16 or len(ciphertext) <= 28:
        raise ValueError("Invalid AES-GCM framing")
    decoded = AESGCM(key).decrypt(ciphertext[:12], ciphertext[12:], None)
    return obj["protocol"], _json_object(decoded)


def parse_event(protocol: int, data: dict, device_id: str, *, now: float,
                connected_at: float) -> PushEvent | None:
    """Use IoT Core messages only; legacy duplicates are deliberately ignored."""
    biz = data.get("bizData")
    if not isinstance(biz, dict) or biz.get("devId") != device_id:
        return None
    if protocol == 1000 and data.get("bizCode") == "devicePropertyMessage":
        properties = biz.get("properties")
        if not isinstance(properties, list):
            return None
        motor = [p for p in properties if isinstance(p, dict) and p.get("code") == "lock_motor_state"]
        if len(motor) != 1 or type(motor[0].get("value")) is not bool:
            return None
        value = motor[0]["value"]
        timestamp = motor[0].get("time")
        kind = "motor"
    elif protocol == 1001 and data.get("bizCode") in ("deviceOnline", "deviceOffline"):
        timestamp = biz.get("time")
        value = None
        kind = "online" if data["bizCode"] == "deviceOnline" else "offline"
    else:
        return None
    if type(timestamp) is not int or not 0 < timestamp <= 2**53:
        return None
    seconds = timestamp / 1000
    if not max(connected_at, now - MAX_EVENT_DELAY) <= seconds <= now:
        return None
    return PushEvent(device_id, seconds, kind, value)


def _open_consumer(access_id, secret, region):
    """Native SDK authentication per Tuya mq_authentication.py; require trusted TLS."""
    import pulsar

    if region not in BROKERS or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", access_id):
        raise ValueError("Unsupported push region or project identifier")
    if len(secret[8:24].encode()) != 16:
        raise ValueError("Invalid push key")
    digest = hashlib.md5(secret.encode()).hexdigest()
    password = hashlib.md5((access_id + digest).encode()).hexdigest()[8:24]
    # Tuya's auth1 expects a JSON-shaped Basic authentication payload.
    auth = pulsar.AuthenticationBasic(auth_params_string=json.dumps({
        "username": '{"username": "' + access_id + '","password"',
        "password": '"' + password + '"}',
        "method": "auth1",
    }))
    trust = ssl.get_default_verify_paths().cafile
    if not trust:
        raise RuntimeError("No system TLS CA bundle")
    native_logger = logging.Logger("edg-pulsar-silent", level=logging.CRITICAL + 1)
    native_logger.addHandler(logging.NullHandler())
    native_logger.propagate = False
    client = pulsar.Client(
        "pulsar+ssl://" + BROKERS[region] + ":7285/",
        authentication=auth, use_tls=True, tls_allow_insecure_connection=False,
        tls_validate_hostname=True, tls_trust_certs_file_path=trust,
        operation_timeout_seconds=10, connection_timeout_ms=10000,
        # Never route native SDK diagnostics (which can include project IDs) to HA.
        logger=native_logger,
    )
    try:
        consumer = client.subscribe(
            f"persistent://{access_id}/out/event", f"{access_id}-sub",
            consumer_type=pulsar.ConsumerType.Failover, receiver_queue_size=32,
        )
    except BaseException:
        client.close()
        raise
    return client, consumer


class PushConsumer:
    """Single project consumer; dispatch sequentially on HA's event loop."""

    def __init__(self, access_id, secret, region):
        self._access_id = access_id
        self._secret = secret
        self._region = region
        self._stop = threading.Event()
        self._thread = None
        self._loop = None
        self._listeners = {}
        self._connected = False
        self._connected_at = 0.0

    def subscribe(self, device_id, listener, connection_listener):
        """Called on the HA event loop; return unsubscribe callback."""
        self._listeners[device_id] = (listener, connection_listener)
        connection_listener(self._connected)
        if self._thread is None:
            self._loop = asyncio.get_running_loop()
            self._thread = threading.Thread(target=self._run, name="edg-tuya-push", daemon=True)
            self._thread.start()

        def unsubscribe():
            self._listeners.pop(device_id, None)

        return unsubscribe

    def stop(self):
        self._stop.set()
        self._listeners.clear()

    async def async_stop(self):
        self.stop()
        if self._thread is not None:
            await asyncio.to_thread(self._thread.join, 25)
            if self._thread.is_alive():
                _LOGGER.warning("Push worker has not yet stopped; reload only after it stops")

    def _deliver_connection(self, connected):
        if self._stop.is_set():
            return
        self._connected = connected
        for _, callback in tuple(self._listeners.values()):
            callback(connected)

    async def _deliver(self, protocol, data, connected_at):
        if self._stop.is_set():
            return
        for device_id, (callback, _) in tuple(self._listeners.items()):
            event = parse_event(protocol, data, device_id, now=time.time(), connected_at=connected_at)
            if event is not None:
                callback(event)

    def _run(self):
        delay = 2
        while not self._stop.is_set():
            client = None
            consumer = None
            try:
                import pulsar
                client, consumer = _open_consumer(self._access_id, self._secret, self._region)
                connected = False
                while not self._stop.is_set():
                    online = consumer.is_connected()
                    if online != connected:
                        connected = online
                        if online:
                            self._connected_at = time.time()
                            delay = 2
                        self._loop.call_soon_threadsafe(self._deliver_connection, online)
                    try:
                        msg = consumer.receive(timeout_millis=1000)
                    except pulsar.Timeout:
                        continue
                    if not connected or not consumer.is_connected() or self._stop.is_set():
                        # Re-check connection before considering queued data.
                        if not self._stop.is_set():
                            consumer.acknowledge(msg)
                        continue
                    try:
                        protocol, data = decode_message(msg.data(), msg.properties().get("em"), self._secret)
                    except Exception:
                        # Invalid messages never mutate state. Fall back immediately.
                        _LOGGER.warning("Push message could not be authenticated or decoded; using REST fallback")
                        self._loop.call_soon_threadsafe(self._deliver_connection, False)
                        consumer.acknowledge(msg)
                        break
                    future = asyncio.run_coroutine_threadsafe(
                        self._deliver(protocol, data, self._connected_at), self._loop
                    )
                    try:
                        future.result(timeout=5)
                    except Exception:
                        future.cancel()
                        raise
                    # ACK only after dispatch; ignored old/unrelated events are consumed too.
                    consumer.acknowledge(msg)
            except Exception as err:
                if not self._stop.is_set():
                    _LOGGER.warning("Tuya push unavailable (%s); using REST fallback", type(err).__name__)
            finally:
                if not self._stop.is_set():
                    self._loop.call_soon_threadsafe(self._deliver_connection, False)
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass
            self._stop.wait(delay)
            delay = min(delay * 2, 300)
