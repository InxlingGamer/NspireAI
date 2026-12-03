"""Model transport limits applied before decoding response bodies."""

MAX_HTTP_ERROR_BYTES = 1024 * 1024
MAX_HTTP_ANSWER_BYTES = 8 * 1024 * 1024


class ResponseLimitError(ValueError):
    pass


def bounded_body_chunks(response, chunks):
    # Skip content decoders: a small compressed chunk can expand before a
    # byte counter around iter_bytes() gets to see it.
    if response.headers.get("content-encoding", "identity").strip().lower() not in ("", "identity"):
        raise ResponseLimitError("Unexpected compressed model response.")
    limit = MAX_HTTP_ANSWER_BYTES if 200 <= response.status_code < 300 else MAX_HTTP_ERROR_BYTES
    remaining = limit
    for chunk in chunks:
        remaining -= len(chunk)
        if remaining < 0:
            raise ResponseLimitError("Model response exceeded the download limit.")
        yield chunk


def sdk_http_client(*, follow_redirects=True):
    """Bound the SDK's underlying stream, including its automatic error reads."""
    from httpx2 import SyncByteStream
    from openai import APIStatusError, DefaultHttpxClient

    class BoundedStream(SyncByteStream):
        def __init__(self, response):
            self.response = response
            self.stream = response.stream

        def __iter__(self):
            try:
                yield from bounded_body_chunks(self.response, self.stream)
            except ResponseLimitError:
                self.response.close()
                raise

        def close(self):
            self.stream.close()

    def request_identity(request):
        request.headers["Accept-Encoding"] = "identity"

    def limit_response(response):
        if not follow_redirects and 300 <= response.status_code < 400:
            response.close()
            raise APIStatusError("The OpenAI API returned an HTTP redirect.", response=response, body=None)
        response.stream = BoundedStream(response)

    return DefaultHttpxClient(follow_redirects=follow_redirects,
                             event_hooks={"request": [request_identity], "response": [limit_response]})
