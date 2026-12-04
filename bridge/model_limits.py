"""Shared limits for one model answer and its tool rounds."""
import threading
import time

from .chatgpt_auth import ChatGPTError
from .deadlines import run_with_timeout

MAX_ANSWER_CHARS = 200_000
MAX_ANSWER_SECONDS = 210
MAX_ANSWER_WORKERS = 4
CHAT_DELETED = "That chat was deleted; its answer was stopped."
_ANSWER_SLOTS = threading.BoundedSemaphore(MAX_ANSWER_WORKERS)


class AnswerBudget:
    def __init__(self, clock=time.monotonic, *, chat_exists=None):
        self.clock = clock
        self.chat_exists = chat_exists
        self.deadline = clock() + MAX_ANSWER_SECONDS
        self.chars = 0

    def check(self):
        if self.clock() >= self.deadline:
            raise ChatGPTError("ChatGPT answer timed out")

    def check_request(self):
        self.check()
        if self.chat_exists is not None and not self.chat_exists():
            raise ChatGPTError(CHAT_DELETED)

    def add(self, text):
        self.check()
        self.chars += len(text)
        if self.chars > MAX_ANSWER_CHARS:
            raise ChatGPTError("ChatGPT answer was too long")
        return text

    def run(self, lock, function, *args):
        def work():
            if not lock.acquire(blocking=False):
                raise ChatGPTError("ChatGPT is still finishing a request")
            try:
                self.check()
                return function(*args)
            finally:
                lock.release()

        try:
            answer = run_with_timeout(work, self.deadline - self.clock(), _ANSWER_SLOTS,
                                      "nspire-model-answer")
        except TimeoutError:
            raise ChatGPTError("ChatGPT answer timed out") from None
        self.check()
        return answer
