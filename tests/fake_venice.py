"""A fake Venice API for tests. No network."""

import copy


class FakeVenice:
    def __init__(self, diem_left=2.0, allocation=10.0, currency="DIEM", can_consume=True,
                 next_epoch="2026-12-18T00:00:00.000Z", models=None, chat_cost_tokens=(500, 1500),
                 chat_error=None, spend_elsewhere=0.0):
        self.diem_left = diem_left
        self.allocation = allocation
        self.currency = currency
        self.can_consume = can_consume
        self.next_epoch = next_epoch
        self.models = models if models is not None else [{
            "id": "test-model", "type": "text",
            "model_spec": {"pricing": {"input": {"usd": 2.0, "diem": 2.0},
                                       "output": {"usd": 10.0, "diem": 10.0}}}}]
        self.chat_cost_tokens = chat_cost_tokens
        self.chat_error = chat_error  # (status, payload) to return from chat
        self.spend_elsewhere = spend_elsewhere  # DIEM other apps burn between calls
        self.calls = []
        self.usd_spent = 0.0

    def price(self):
        p = self.models[0]["model_spec"]["pricing"]
        return p["input"]["diem"], p["output"]["diem"]

    def __call__(self, method, url, headers, body, timeout):
        assert headers["Authorization"].startswith("Bearer ")
        path = url.split("/api/v1", 1)[1]
        self.calls.append((method, path, copy.deepcopy(body)))
        if path == "/billing/balance":
            self.diem_left = max(0.0, self.diem_left - self.spend_elsewhere)
            return 200, {"canConsume": self.can_consume, "consumptionCurrency": self.currency,
                         "balances": {"diem": self.diem_left, "usd": 25, "bundledCredits": None,
                                      "earnedCredits": None},
                         "diemEpochAllocation": self.allocation}
        if path == "/api_keys/rate_limits":
            return 200, {"data": {"nextEpochBegins": self.next_epoch, "balances": {"DIEM": self.diem_left}}}
        if path.startswith("/models"):
            return 200, {"data": self.models}
        if path == "/chat/completions":
            if self.chat_error:
                return self.chat_error
            p_in, p_out = self.price()
            pt, ct = self.chat_cost_tokens
            cost = (pt * p_in + ct * p_out) / 1e6
            # Venice spends DIEM first, then USD. Track any spill so tests can prove there is none.
            from_diem = min(cost, self.diem_left)
            self.diem_left -= from_diem
            self.usd_spent += cost - from_diem
            return 200, {"choices": [{"message": {"role": "assistant",
                                                  "content": "Title: Test\nMeta description: x\nSlug: test\n\n# Test\nBody [CHECK]"},
                                      "finish_reason": "stop"}],
                         "usage": {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct}}
        return 404, {"error": "not found"}

    def chat_count(self):
        return sum(1 for c in self.calls if c[1] == "/chat/completions")
