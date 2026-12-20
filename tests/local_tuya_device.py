"""A stand-in for a Tuya device on a local port, for running the real TinyTuya client.

It speaks the device side of protocol 3.1, 3.3, 3.4 and 3.5, as far as a scan
and a status read go. It builds and checks every frame itself, without
TinyTuya's helpers, so a TinyTuya release that gets the framing, the encryption
or the session key wrong fails against it. It closes the connection on a frame
its key or version can't read, or resets it when asked to. It was written
against TinyTuya 1.21.2 and never compared with a real device's traffic, so it
shows that TinyTuya still talks the way that release did. Nothing here leaves
127.0.0.1.
"""

import binascii
import hashlib
import hmac
import json
import os
import socket
import struct
import threading

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ADDRESS = "127.0.0.1"
VERSIONS = ("3.1", "3.3", "3.4", "3.5")

# Commands, as TinyTuya's command_types names them
SESS_KEY_NEG_START, SESS_KEY_NEG_RESP, SESS_KEY_NEG_FINISH = 3, 4, 5
STATUS, HEART_BEAT, DP_QUERY, CONTROL_NEW = 8, 9, 0x0A, 0x0D
DP_QUERY_NEW, UPDATEDPS, LAN_EXT_STREAM = 0x10, 0x12, 0x40
# Their payloads go without the "3.x" version header.
NO_VERSION_HEADER = {DP_QUERY, DP_QUERY_NEW, UPDATEDPS, HEART_BEAT, SESS_KEY_NEG_START,
                     SESS_KEY_NEG_RESP, SESS_KEY_NEG_FINISH, LAN_EXT_STREAM}

# A gateway's reply to a status request that names no sub-device
DATA_UNVALID = b"json obj data unvalid"

HEADER_55AA = struct.Struct(">4I")     # prefix, seqno, cmd, length
HEADER_6699 = struct.Struct(">IHIII")  # prefix, unknown, seqno, cmd, length
PREFIX_55AA, SUFFIX_55AA = 0x000055AA, 0x0000AA55
PREFIX_6699, SUFFIX_6699 = 0x00006699, 0x00009966
MAX_FRAME = 0x10000


class LocalDevice:
    """One device at ADDRESS:port, with a version and a local key.

    answer(cmd, request) may return the (cmd, reply) messages to send instead
    of the device's usual status reply, where a reply is a dict (sent as JSON)
    or bytes (sent as they are). silent: it reads every request and never
    answers. resets: it resets the connection on a frame it can't read, where
    it otherwise closes it. answers_wrong_key: the key a client will try, for
    a 3.4/3.5 device that answers a handshake its own key can't read, as some
    real devices do. On 3.4, about one such answer in 16 decrypts with the
    client's key by chance. This one always does, but the proof in it is wrong.

    connections counts the TCP connections it accepted. requests lists the
    (cmd, request) it could read, in order. errors lists anything that went
    wrong in the stand-in itself, which a test should treat as a failure.
    """

    def __init__(self, version, key, dev_id="device-id", dps=None, answer=None,
                 silent=False, resets=False, answers_wrong_key=None):
        if version not in VERSIONS:
            raise ValueError(f"version {version!r}: the stand-in speaks {', '.join(VERSIONS)}")
        for name, value in (("key", key), ("answers_wrong_key", answers_wrong_key)):
            if value is not None and len(value.encode("latin1")) != 16:
                raise ValueError(f"{name}: a local key is 16 characters")
        self.version = version
        self.key = key.encode("latin1")
        self.dev_id = dev_id
        self.dps = {"1": True, "2": 7} if dps is None else dps
        self.answer = answer
        self.silent = silent
        self.resets = resets
        self.answers_wrong_key = answers_wrong_key
        self.connections = 0
        self.requests = []
        self.errors = []
        self._lock = threading.Lock()
        self._closed = False
        self._listener = socket.create_server((ADDRESS, 0))
        self._listener.settimeout(0.1)   # so the accept loop sees close()
        self.port = self._listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        self._closed = True
        self._listener.close()

    def _accept(self):
        while not self._closed:
            try:
                conn, _ = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with self._lock:
                self.connections += 1
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        session = {"key": self.key, "local_nonce": None, "remote_nonce": None,
                   "ready": False, "seqno": 0}
        with conn:
            try:
                conn.settimeout(10)
                # Each reply goes out at once, not held back behind the one before it.
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                while True:
                    frame = _read_frame(conn)
                    if frame is not None and self.silent:
                        continue
                    if frame is None or not self._handle(conn, session, *frame):
                        break                       # unreadable: hang up
                if self.resets:
                    # Closing with no linger time sends a reset.
                    conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            except (EOFError, OSError):
                return                              # the client hung up
            except Exception as e:
                with self._lock:
                    self.errors.append(repr(e))

    def _handle(self, conn, session, six, data):
        """Answer one frame. False: hang up."""
        v = self.version
        handshake = v in ("3.4", "3.5")
        cmd, seqno, payload = self._open(session, six, data)
        # Before 3.5 a device answers under the request's sequence number.
        echo = None if v == "3.5" else seqno
        if payload is None:
            if handshake and self.answers_wrong_key and cmd == SESS_KEY_NEG_START:
                # It can't read the client's nonce, so its proof can't be right.
                proof = hmac.new(self.key, os.urandom(16), hashlib.sha256).digest()
                under = dict(session, key=self.answers_wrong_key.encode("latin1"))
                self._send(conn, under, SESS_KEY_NEG_RESP, os.urandom(16) + proof, echo)
                return True
            return False
        if handshake and cmd == SESS_KEY_NEG_START:
            if len(payload) < 16:
                return False
            session["local_nonce"], session["remote_nonce"] = payload[:16], os.urandom(16)
            proof = hmac.new(self.key, session["local_nonce"], hashlib.sha256).digest()
            self._send(conn, session, SESS_KEY_NEG_RESP, session["remote_nonce"] + proof, echo)
            return True
        if handshake and cmd == SESS_KEY_NEG_FINISH:
            if session["local_nonce"] is None or not hmac.compare_digest(
                    payload[:32], hmac.new(self.key, session["remote_nonce"], hashlib.sha256).digest()):
                return False
            session["key"] = _session_key(v, self.key, session["local_nonce"], session["remote_nonce"])
            session["ready"] = True
            return True                             # the last step gets no reply
        if handshake and not session["ready"]:
            return False                            # nothing before the handshake
        if v != "3.1" and payload.startswith(v.encode()):
            payload = payload[len(v) + 12:]
        try:
            if v == "3.3":
                payload = _ecb(self.key, payload, encrypt=False)
            request = json.loads(payload)
        except ValueError:
            return False                            # not readable with this key
        if not isinstance(request, dict):
            return False
        with self._lock:
            self.requests.append((cmd, request))
        replies = self.answer(cmd, request) if self.answer else None
        for reply_cmd, body in self._status(cmd) if replies is None else replies:
            # Only the answer itself: anything else is the device speaking up unasked.
            self._send(conn, session, reply_cmd, body, echo if reply_cmd == cmd else None)
            echo = None
        return True

    def _status(self, cmd):
        if cmd == LAN_EXT_STREAM:
            return [(cmd, {"reqType": "subdev_online_stat_report",
                           "data": {"online": [], "offline": []}})]
        reply = {"dps": self.dps}
        if self.version in ("3.1", "3.3"):
            reply["devId"] = self.dev_id
        return [(cmd, reply)]

    def _open(self, session, six, data):
        """(cmd, seqno, payload), with payload None when this device can't read the frame."""
        v = self.version
        if six:
            _, _, seqno, cmd, length = HEADER_6699.unpack_from(data)
            if v != "3.5" or length < 12 + 16:      # a nonce and a tag at least
                return cmd, seqno, None
            nonce, sealed = data[HEADER_6699.size:HEADER_6699.size + 12], \
                data[HEADER_6699.size + 12:HEADER_6699.size + length]
            try:
                return cmd, seqno, AESGCM(session["key"]).decrypt(nonce, sealed, data[4:HEADER_6699.size])
            except InvalidTag:
                return cmd, seqno, None
        _, seqno, cmd, _ = HEADER_55AA.unpack_from(data)
        mac_size = 32 if v == "3.4" else 4
        if v == "3.5" or len(data) < HEADER_55AA.size + mac_size + 4:
            return cmd, seqno, None
        signed, mac = data[:-(mac_size + 4)], data[-(mac_size + 4):-4]
        if not hmac.compare_digest(mac, _mac(v, session["key"], signed)):
            return cmd, seqno, None
        payload = signed[HEADER_55AA.size:]
        if v == "3.4":
            try:
                payload = _ecb(session["key"], payload, encrypt=False)
            except ValueError:
                return cmd, seqno, None
        return cmd, seqno, payload

    def _send(self, conn, session, cmd, body, seqno=None):
        """seqno: the request's, for its answer. None: the device's own count."""
        v = self.version
        if isinstance(body, dict):
            body = json.dumps(body).encode()
        header = b"" if v == "3.1" or cmd in NO_VERSION_HEADER else v.encode() + bytes(12)
        retcode = struct.pack(">I", 0)
        if seqno is None:
            session["seqno"] += 1
            seqno = session["seqno"]
        if v == "3.5":
            nonce, raw = os.urandom(12), retcode + header + body
            head = HEADER_6699.pack(PREFIX_6699, 0, seqno, cmd, 12 + len(raw) + 16)
            sealed = AESGCM(session["key"]).encrypt(nonce, raw, head[4:])
            conn.sendall(head + nonce + sealed + struct.pack(">I", SUFFIX_6699))
            return
        if v == "3.4":
            payload = retcode + _ecb(session["key"], header + body, encrypt=True)
        elif v == "3.3":
            payload = retcode + header + _ecb(self.key, body, encrypt=True)
        else:
            payload = retcode + body
        mac_size = 32 if v == "3.4" else 4
        signed = HEADER_55AA.pack(PREFIX_55AA, seqno, cmd, len(payload) + mac_size + 4) + payload
        conn.sendall(signed + _mac(v, session["key"], signed) + struct.pack(">I", SUFFIX_55AA))


def _read_frame(conn):
    """(six, data) for the next whole frame, None for something that isn't one.
    Raises EOFError when the client hangs up."""
    data = _recv(conn, 4)
    prefix = struct.unpack(">I", data)[0]
    if prefix not in (PREFIX_55AA, PREFIX_6699):
        return None
    six = prefix == PREFIX_6699
    head = HEADER_6699 if six else HEADER_55AA
    data += _recv(conn, head.size - 4)
    length = head.unpack(data)[-1]
    if length > MAX_FRAME:
        return None
    return six, data + _recv(conn, length + (4 if six else 0))


def _recv(conn, size):
    data = b""
    while len(data) < size:
        chunk = conn.recv(size - len(data))
        if not chunk:
            raise EOFError
        data += chunk
    return data


def _mac(version, key, signed):
    """A 55AA frame's checksum: HMAC-SHA256 in 3.4, CRC32 before it."""
    if version == "3.4":
        return hmac.new(key, signed, hashlib.sha256).digest()
    return struct.pack(">I", binascii.crc32(signed) & 0xFFFFFFFF)


def _ecb(key, data, encrypt):
    cipher = Cipher(algorithms.AES(key), modes.ECB())
    if encrypt:
        padder = padding.PKCS7(128).padder()
        data = padder.update(data) + padder.finalize()
        encryptor = cipher.encryptor()
        return encryptor.update(data) + encryptor.finalize()
    decryptor = cipher.decryptor()
    data = decryptor.update(data) + decryptor.finalize()   # ValueError unless whole blocks
    unpadder = padding.PKCS7(128).unpadder()
    return unpadder.update(data) + unpadder.finalize()     # ValueError on a wrong key, mostly


def _session_key(version, key, local_nonce, remote_nonce):
    """The key both sides switch to once the handshake's proofs check out."""
    mixed = bytes(a ^ b for a, b in zip(local_nonce, remote_nonce))
    if version == "3.4":
        encryptor = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
        return encryptor.update(mixed) + encryptor.finalize()
    return AESGCM(key).encrypt(local_nonce[:12], mixed, None)[:16]
