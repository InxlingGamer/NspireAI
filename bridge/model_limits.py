"""Shared limits for one model answer and its tool rounds."""
import threading
import time

from .chatgpt_auth import ChatGPTError
from .deadlines import run_with_timeout

MAX_ANSWER_CHARS = 200_000
MAX_ANSWER_SECONDS = 10 * 60
MAX_ANSWER_WORKERS = 4
_ANSWER_SLOTS = threading.BoundedSemaphore(MAX_ANSWER_WORKERS)


class AnswerBudget:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.deadline = clock() + MAX_ANSWER_SECONDS
        self.chars = 0

    def check(self):
        if self.clock() >= self.deadline:
            raise ChatGPTError("ChatGPT answer timed out")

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
