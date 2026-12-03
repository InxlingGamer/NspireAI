"""Wire format shared by the Ndless TI_NN service and the Mac helper."""
from __future__ import annotations
import struct
import time
from dataclasses import dataclass
from typing import Iterable

MAGIC = b"NSAI"
VERSION = 1
HEADER = struct.Struct(">4sBBIHI")  # magic, version, opcode, request, conversation, payload length
# TI's NavNet API documents a maximum service payload of 254 bytes.  Keep
# enough room for the NSAI header and the NavNet framing rather than relying
# on the larger buffers exposed by one particular CX II host connector.
MAX_PAYLOAD = 224
# Rendered image blocks and framebuffer dumps are far larger than text.
MAX_MESSAGE_PAYLOAD = 1024 * 1024
OP_PING, OP_PONG = 1, 2
OP_REQUEST, OP_RESPONSE, OP_ERROR = 3, 4, 5
OP_CANCEL, OP_NEW = 6, 7
OP_FRAGMENT = 8
# Protocol 2 (thin-terminal page): see src/page/page.c.
OP_HELLO = 9      # page -> host: "v=2;w=320;h=240;bpp=4;max=..;n=..;sid=..;mv=.."
OP_BLOCK = 10     # host -> page: rendered image block (bridge/imagecodec.py)
OP_SCREEN = 11    # host -> page: overlay screen with a key table
OP_ACTION = 12    # page -> host: action string chosen on a screen
OP_STATE = 13     # host -> page: "s=<session>;t=<title>;mv=<menu version>"
OP_DUMP_REQ = 14  # host -> page: send the framebuffer
OP_DUMP = 15      # page -> host: u16 w, u16 h, u8 format 1, runs {u8 n, u16 rgb565}
OP_INJECT = 16    # host -> page: key events for unattended tests
OP_CLEAR = 17     # host -> page: drop all history blocks
OP_PREVIEW_REQ = 18  # page -> host: input text to typeset; request id = input revision
OP_PREVIEW = 19   # host -> page: typeset input (BLOCK layout), empty = nothing to show
OP_IME_REQ = 20   # page -> host: u8 0x80 (word suggestions), then the letters; id = revision
OP_IME = 21       # host -> page: u8 n, u8 flags, u8 page, u8 0, n x {u8 consumed, u8 len, text}, BLOCK image
OP_IME_PICK = 22  # unused since pinyin input was removed (old pages: ignored)
OP_BYE = 23       # page -> host: the page is closing; stay quiet so no packet meets a freed callback
FRAGMENT_HEADER = struct.Struct(">BBII")  # original opcode, reserved, total, offset
MAX_PARTIAL_MESSAGES = 8
PARTIAL_MESSAGE_SECONDS = 60
PAGE_DUMP_WIDTH = 320
PAGE_DUMP_HEIGHT = 240
# Upper bounds for what the page may send, per opcode. The stock page's transmit
# buffers (src/page/page.c) are smaller: request 964 (INPUT_CAP 900 + tags), preview 900,
# IME 42, action 200, hello 128, pong 48. The limits leave about 2x headroom so a page
# build with slightly larger buffers still works; they only bound memory.
PAGE_REQUEST_BYTES = 2048
PAGE_PAYLOAD_LIMITS = {
    OP_PING: 16, OP_PONG: 128, OP_REQUEST: PAGE_REQUEST_BYTES, OP_CANCEL: 0, OP_NEW: 0,
    OP_HELLO: 256, OP_ACTION: 512, OP_DUMP: 5 + 3 * PAGE_DUMP_WIDTH * PAGE_DUMP_HEIGHT,
    OP_PREVIEW_REQ: 2048, OP_IME_REQ: 128, OP_BYE: 16,
}

def encode(opcode: int, request_id: int, conversation_id: int, payload: bytes) -> bytes:
    if not 0 <= opcode <= 255 or not 0 <= request_id <= 0xFFFFFFFF or not 0 <= conversation_id <= 0xFFFF:
        raise ValueError("frame field out of range")
    if len(payload) > MAX_PAYLOAD:
        raise ValueError("payload too large")
    return HEADER.pack(MAGIC, VERSION, opcode, request_id, conversation_id, len(payload)) + payload


def fragment(opcode: int, request_id: int, conversation_id: int, payload: bytes) -> Iterable[bytes]:
    """Yield one frame or ordered OP_FRAGMENT frames for a logical message."""
    if len(payload) > MAX_MESSAGE_PAYLOAD:
        raise ValueError("message too large")
    if len(payload) <= MAX_PAYLOAD:
        yield encode(opcode, request_id, conversation_id, payload)
        return
    chunk_size = MAX_PAYLOAD - FRAGMENT_HEADER.size
    offset = 0
    while offset < len(payload):
        chunk = payload[offset:offset + chunk_size]
        fragment_payload = FRAGMENT_HEADER.pack(opcode, 0, len(payload), offset) + chunk
        yield encode(OP_FRAGMENT, request_id, conversation_id, fragment_payload)
        offset += len(chunk)

def decode(frame: bytes) -> tuple[int, int, int, bytes]:
    if len(frame) < HEADER.size:
        raise ValueError("short frame")
    magic, version, opcode, request_id, conversation_id, length = HEADER.unpack_from(frame)
    if magic != MAGIC or version != VERSION:
        raise ValueError("invalid frame header")
    payload = frame[HEADER.size:]
    if length != len(payload) or length > MAX_PAYLOAD:
        raise ValueError("invalid payload length")
    return opcode, request_id, conversation_id, payload


@dataclass
class FragmentBuffer:
    opcode: int
    total: int
    data: bytearray
    next_offset: int = 0

    def add(self, payload: bytes) -> bytes | None:
        if len(payload) < FRAGMENT_HEADER.size:
            raise ValueError("short fragment")
        opcode, reserved, total, offset = FRAGMENT_HEADER.unpack_from(payload)
        if reserved != 0 or opcode != self.opcode or total != self.total or offset != self.next_offset:
            raise ValueError("fragment sequence mismatch")
        chunk = payload[FRAGMENT_HEADER.size:]
        self.data.extend(chunk)
        self.next_offset += len(chunk)
        if self.next_offset > self.total:
            raise ValueError("fragment data exceeds message length")
        return bytes(self.data) if self.next_offset == self.total else None


class FragmentReassembler:
    def __init__(self, limits=None, clock=time.monotonic):
        self._buffers: dict[tuple[int, int], tuple[float, FragmentBuffer]] = {}
        self._limits = limits
        self._clock = clock

    def expire(self) -> None:
        now = self._clock()
        for key, (expires, _) in list(self._buffers.items()):
            if expires <= now:
                del self._buffers[key]

    def add(self, conversation_id: int, request_id: int, payload: bytes) -> tuple[int, bytes] | None:
        if len(payload) < FRAGMENT_HEADER.size:
            raise ValueError("short fragment")
        opcode, reserved, total, offset = FRAGMENT_HEADER.unpack_from(payload)
        limit = MAX_MESSAGE_PAYLOAD if self._limits is None else self._limits.get(opcode, 0)
        if reserved != 0 or not 0 < total <= limit or not offset < total:
            raise ValueError("invalid fragment header")
        self.expire()
        key = (conversation_id, request_id)
        if offset == 0:
            self._buffers.pop(key, None)
            if len(self._buffers) >= MAX_PARTIAL_MESSAGES:
                del self._buffers[next(iter(self._buffers))]
            self._buffers[key] = (self._clock() + PARTIAL_MESSAGE_SECONDS,
                                  FragmentBuffer(opcode, total, bytearray()))
        pending = self._buffers.get(key)
        if pending is None:
            raise ValueError("fragment without start")
        _, buffer = pending
        try:
            complete = buffer.add(payload)
        except Exception:
            self._buffers.pop(key, None)
            raise
        if complete is None:
            return None
        self._buffers.pop(key, None)
        return buffer.opcode, complete
