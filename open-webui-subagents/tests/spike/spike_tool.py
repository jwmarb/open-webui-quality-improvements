"""
title: Subagent spike (temporary)
version: 0.0.1
description: Throwaway probe of Open WebUI 0.12.3 internals. Not shipped.
"""

import asyncio
import json
import time
import traceback
from uuid import uuid4

LOG = []  # module-level: survives between calls within one server process


def _log(**kw):
    kw["t"] = round(time.time(), 2)
    LOG.append(kw)


class Tools:
    def __init__(self):
        pass

    async def spike_env(self, note: str = "", __request__=None, __user__=None, __metadata__=None,
                        __chat_id__=None, __message_id__=None, __event_emitter__=None) -> str:
        """
        Report the runtime environment of this tool call (diagnostic).
        :param note: any text
        """
        out = {"internal": getattr(__request__.state, "internal", None) if __request__ else "no-request",
               "chat_id": __chat_id__, "message_id": __message_id__,
               "has_emitter": __event_emitter__ is not None,
               "meta_keys": sorted((__metadata__ or {}).keys()),
               "tool_ids": (__metadata__ or {}).get("tool_ids"),
               "filter_ids": (__metadata__ or {}).get("filter_ids"),
               "user_id": (__user__ or {}).get("id")}
        try:
            from open_webui.models.chats import Chats, ChatForm  # noqa
            from open_webui.models.chat_messages import ChatMessages  # noqa
            from open_webui.tasks import create_task, stop_item_tasks, has_active_tasks  # noqa
            from open_webui.utils.subagents import _build_request, process_pending_internal_messages  # noqa
            out["imports"] = "ok"
        except Exception as e:
            out["imports"] = repr(e)
        _log(kind="env", **out)
        return json.dumps(out)

    async def spike_spawn(self, task: str, delay: int = 0, max_tokens: int = 0, __request__=None, __user__=None, __metadata__=None,
                          __chat_id__=None, __message_id__=None) -> str:
        """
        Spawn a background internal child chat that runs `task`, then post a pending notice to this chat and wake it.
        :param task: prompt for the child
        """
        from open_webui.models.chats import Chats, ChatForm
        from open_webui.models.chat_messages import ChatMessages
        from open_webui.models.users import UserModel
        from open_webui.tasks import create_task, has_active_tasks
        from open_webui.utils.subagents import _build_request, process_pending_internal_messages
        from open_webui.utils.misc import get_message_list

        meta = __metadata__ or {}
        user = UserModel(**__user__)
        model_id = meta.get("model_id") or (meta.get("model") or {}).get("id")
        chat_id, um, am = str(uuid4()), str(uuid4()), str(uuid4())
        now = int(time.time())
        tool_ids = list(meta.get("tool_ids") or [])
        await Chats.insert_new_chat(chat_id, user.id, ChatForm(chat={
            "id": chat_id, "title": f"Spike child: {task[:40]}", "models": [model_id],
            "history": {"currentId": am, "messages": {
                um: {"id": um, "parentId": None, "childrenIds": [am], "role": "user", "content": task,
                     "timestamp": now, "models": [model_id]},
                am: {"id": am, "parentId": um, "childrenIds": [], "role": "assistant", "content": "",
                     "done": False, "model": model_id, "timestamp": now}}},
            "messages": [{"role": "user", "content": task}]}),
            internal_meta={"internal": True, "type": "subagent", "parent_chat_id": __chat_id__,
                           "spike": True})
        parent_chat_id = __chat_id__
        source = __request__
        snapshot = {"model_id": model_id, "session_id": meta.get("session_id"), "tool_ids": tool_ids,
                    "skill_ids": meta.get("skill_ids") or [], "chat_context": meta.get("chat_context"),
                    "filter_ids": meta.get("filter_ids") or [], "features": meta.get("features") or {},
                    "variables": meta.get("variables") or {}}

        async def child():
            t0 = time.time()
            try:
                req = await _build_request(source, user.id, internal=True)
                req.state.max_tool_call_iterations = 5
                fd = {"model": model_id, "params": {}, "stream": True, "chat_id": chat_id, "id": am,
                      "parent_id": None, "user_message": {"id": um, "role": "user", "content": task},
                      "messages": [{"role": "user", "content": task}],
                      "session_id": f"subagent:{chat_id}", "background_tasks": {}, "tool_ids": tool_ids,
                      "features": {}, "files": [], "variables": {}}
                if max_tokens:
                    fd["params"] = {"max_tokens": max_tokens}
                res = await source.app.state.CHAT_COMPLETION_HANDLER(req, fd, user=user)
                msg = await Chats.get_message_by_id_and_message_id(chat_id, am)
                _log(kind="child-done", secs=round(time.time() - t0, 1),
                     handler_result=json.loads(json.dumps(res, default=str))[:2000] if isinstance(res, str) else json.loads(json.dumps(res, default=str)),
                     msg_keys=sorted((msg or {}).keys()), finish_reason=(msg or {}).get("finish_reason"),
                     content=str((msg or {}).get("content"))[:300], error=(msg or {}).get("error"),
                     output_types=[o.get("type") for o in (msg or {}).get("output") or []])
                summary = (msg or {}).get("content") or ""
            except BaseException as e:
                _log(kind="child-exc", err=repr(e), tb=traceback.format_exc()[-1500:])
                summary = f"child failed: {e!r}"
                if isinstance(e, asyncio.CancelledError):
                    raise
            if delay:
                await asyncio.sleep(delay)
            # post pending notice to parent
            try:
                pm = str(uuid4())
                async with Chats._chat_transaction(parent_chat_id) as (_, parent):
                    import copy as _copy
                    ch = _copy.deepcopy(parent.chat or {})  # shallow copy => SQLAlchemy sees no change
                    hist = ch.setdefault("history", {})
                    msgs = hist.setdefault("messages", {})
                    done = [m for m in msgs.values() if m.get("role") == "assistant" and m.get("done") is not False]
                    pid = max(done, key=lambda m: m.get("timestamp", 0))["id"] if done else None
                    active = await has_active_tasks(source.app.state.redis, parent_chat_id)
                    pmsg = {"id": pm, "parentId": pid, "childrenIds": [], "role": "user",
                            "content": f"[SPIKE SUBAGENT COMPLETE]\n{summary}", "model": model_id,
                            "meta": {"internal": True, "type": "subagent", "delegation_id": "spike",
                                     "subagent_chat_id": chat_id, **({"status": "pending"} if active else {})},
                            "timestamp": int(time.time())}
                    msgs[pm] = pmsg
                    if pid:
                        msgs[pid].setdefault("childrenIds", []).append(pm)
                    parent.chat = {**ch, "history": hist}
                    parent.updated_at = int(time.time())
                await ChatMessages.upsert_message(message_id=pm, chat_id=parent_chat_id, user_id=user.id, data=pmsg)
                _log(kind="notice-posted", parent_active=active)
                if not await has_active_tasks(source.app.state.redis, parent_chat_id):
                    await process_pending_internal_messages(source, parent_chat_id, user.id, snapshot)
                    _log(kind="wake-called")
                else:
                    _log(kind="wake-deferred")
            except BaseException as e:
                _log(kind="notice-exc", err=repr(e), tb=traceback.format_exc()[-1500:])

        tid, task_obj = await create_task(source.app.state.redis, child(), id=chat_id)
        active = await has_active_tasks(source.app.state.redis, chat_id)
        _log(kind="spawned", child_chat_id=chat_id, task_id=tid, child_active=active)
        return json.dumps({"status": "dispatched", "child_chat_id": chat_id, "child_active": active,
                           "note": "Do not wait. End your turn now."})

    async def spike_stop(self, child_chat_id: str, __request__=None) -> str:
        """
        Stop a child's tasks and report activity before/after.
        :param child_chat_id: id
        """
        from open_webui.tasks import stop_item_tasks, has_active_tasks
        r = __request__.app.state.redis
        before = await has_active_tasks(r, child_chat_id)
        res = await stop_item_tasks(r, child_chat_id)
        await asyncio.sleep(0.5)
        after = await has_active_tasks(r, child_chat_id)
        _log(kind="stop", before=before, after=after, res=str(res))
        return json.dumps({"before": before, "after": after, "res": str(res)})

    async def spike_log(self, clear: bool = False) -> str:
        """
        Return the spike event log.
        :param clear: clear afterwards
        """
        out = json.dumps(LOG, default=str)
        if clear:
            LOG.clear()
        return out
