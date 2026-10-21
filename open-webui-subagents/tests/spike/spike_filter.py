"""
title: Subagent spike filter (temporary)
version: 0.0.1
"""
import json, time


class Filter:
    def __init__(self):
        pass

    async def inlet(self, body: dict, __request__=None, __metadata__=None) -> dict:
        with open("/tmp/subagent_spike_filter.log", "a") as f:
            f.write(json.dumps({"t": time.time(), "chat_id": (__metadata__ or {}).get("chat_id"),
                                "internal": getattr(__request__.state, "internal", None) if __request__ else None,
                                "tool_ids": body.get("tool_ids")}) + "\n")
        return body

    async def outlet(self, body: dict, __metadata__=None) -> dict:
        last = (body.get("messages") or [{}])[-1]
        with open("/tmp/subagent_spike_filter.log", "a") as f:
            f.write(json.dumps({"outlet": True, "chat_id": body.get("chat_id"), "id": body.get("id"),
                                "finish_reason": last.get("finish_reason"), "usage": last.get("usage")}) + "\n")
        return body
