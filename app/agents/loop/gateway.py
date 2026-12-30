"""Opt-in bridge to an already configured project gateway. No credentials or HTTP code."""
from threading import Lock


class Gateway:

    def __init__(self, send, *, enabled=False, limit=0):
        if type(limit) is not int or limit < 0:
            raise ValueError('BUDGET')
        self.enabled = enabled is True
        self.limit = limit
        self.calls = 0
        self._send = send
        self._lock = Lock()

    def __call__(self, *, messages, tools):
        with self._lock:
            if not self.enabled or self.calls >= self.limit:
                raise RuntimeError('PROVIDER_DISABLED_OR_BUDGET')
            self.calls += 1
        # send must perform a single bounded request, no retries. It returns a plain dict.
        result = self._send(messages=messages, tools=tools)
        choices = result.get('choices')
        if not isinstance(choices, list) or len(choices) != 1:
            raise ValueError('CHOICE_COUNT')
        item = choices[0]
        if item.get('finish_reason') != 'tool_calls':
            raise ValueError('INCOMPLETE_TOOL_CALL')
        return item['message']
