"""Host stand-in for the ``fx`` seam.

The real ``OpenWebUIEffects`` methods lazy-import ``open_webui.*`` and
``sqlalchemy``. ``open_webui`` is not installed in the offline test
environment, and ``sqlalchemy`` is (2.0.x), so this module installs an
in-memory stand-in for those internals in ``sys.modules`` — once per host.
The real methods then run over the stand-in, so the shipping write half
executes offline without per-test module surgery.

This is test infrastructure: it is imported by ``tests/test_tool_runtime.py``
and owns the host stubs. The read/write scenarios drive the real effects over
the host and assert the SQL projection through ``host.statements``.
``install(host)`` is idempotent per host: each
``Host`` gets its own closures, re-installing swaps the stubs over, and
``uninstall()`` restores whatever was there before (including a real
``sqlalchemy``).
"""
from __future__ import annotations

import asyncio
import copy
import contextlib
import sys
import time
import types


class Chat:
    """A chat row: id, user_id, meta, and the blob. ``lock_blob`` makes any read
    of ``.chat`` observable, so a scenario can prove the path it exercised stayed
    meta-only."""

    def __init__(self, id, user_id, meta=None, chat=None):
        self.id, self.user_id, self.meta = id, user_id, meta or {}
        self._chat = chat if chat is not None else {"history": {"currentId": None, "messages": {}}}
        self.lock_blob = False
        self.blob_reads = 0
        self.updated_at = 0

    @property
    def chat(self):
        if self.lock_blob:
            self.blob_reads += 1
        return self._chat

    @chat.setter
    def chat(self, value):
        self._chat = value


class User:
    def __init__(self, id, role="user"):
        self.id, self.role = id, role


def _add_child_id_to_parent(messages, parent_id, child_id):
    """Mirror of production ChatTable._add_child_id_to_parent (chats.py v0.12.3): register
    child_id on the parent's childrenIds, only if the parent exists and does not list it yet."""
    parent = messages.get(parent_id) if parent_id else None
    if not isinstance(parent, dict):
        return False
    child_ids = parent.get("childrenIds")
    if not isinstance(child_ids, list):
        child_ids = []
        parent["childrenIds"] = child_ids
    if child_id in child_ids:
        return False
    child_ids.append(child_id)
    return True


# --- the in-memory Open WebUI ---------------------------------------------

class Host:
    """In-memory Open WebUI: chats, users, tasks, config, terminals, sockets."""

    def __init__(self):
        self.chats: dict[str, Chat] = {}
        self.users: dict[str, User] = {}
        self.active: set[str] = set()              # chats with an in-flight turn
        self.tasks: dict[str, asyncio.Task] = {}   # child_chat_id -> task
        self.stopped: list[str] = []
        self.fail_post = 0                        # test injection: make the next parent write raise
        self.config: dict = {}
        self.config_raise = False                   # test injection: make Config.get raise
        self.terminal_connections: list[dict] = []
        self.sio_emits: list[dict] = []
        self.wake_calls: list[dict] = []
        self.embeds: dict[tuple, list] = {}        # (chat_id, message_id) -> embeds
        self.message_upserts: list[tuple] = []     # (chat_id, message_id, data)
        self.flag_modified_calls: list[tuple] = []
        self.no_side_table: set[str] = set()       # chats the side table knows nothing of
        self.lock_new_chats = False                # when set, add_chat creates chats with lock_blob on
        self._side_seq = 0                          # monotonic created_at for side-table rows
        self.build_request_internal: bool | None = None
        # read accounting (the whole point of the meta-only reads is which of these
        # a scenario is allowed to touch, so the counters are assertions' inputs)
        self.get_chat_calls = 0                    # FULL chat reads (blob)
        self.chat_meta_calls = 0                   # one-chat meta reads
        self.chat_metas_calls = 0                  # batched meta reads
        self.chat_metas_chunks: list[list[str]] = []
        self.side_table_reads = 0                  # chat_message side-table reads
        # models (for load_agents)
        # statement recording (the meta-only read/write scenarios assert the projection
        # through this, not through the rows: which columns were selected/updated, on which
        # table, with which predicate/lock). `commits` counts the commit the write path made.
        self.statements: list = []
        self.commits = 0
        self._models_get_all = None
        # the request stand-in
        self.request = self._build_request()

    def _build_request(self):
        state = types.SimpleNamespace()
        state.redis = self
        state.CHAT_COMPLETION_HANDLER = None
        app = types.SimpleNamespace(state=state)
        return types.SimpleNamespace(app=app)

    # -- setup helpers ------------------------------------------------
    def add_user(self, user_id, role="user"):
        self.users[user_id] = User(user_id, role)
        return self.users[user_id]

    def add_chat(self, chat_id, user_id, meta=None, chat=None):
        c = Chat(chat_id, user_id, meta=meta, chat=chat)
        c.lock_blob = self.lock_new_chats
        self.chats[chat_id] = c
        return c


    def _record_side(self, chat_id, message_id, data):
        # The chat_message side table is a log of the dual-writes, not a view of the blob:
        # insert_new_chat records the seed messages, upsert_message / run_turn record each
        # completion. A later write to the same message id supersedes the earlier one's payload,
        # but created_at is stamped once (on the first write), as in production's insert path —
        # an upsert updates the row in place and does not move created_at.
        existing = next((d for c, m, d in self.message_upserts if c == chat_id and m == message_id), None)
        if existing is None:
            self._side_seq += 1
            created_at = self._side_seq
        else:
            created_at = existing["created_at"]
        self.message_upserts.append((chat_id, message_id, dict(data, created_at=created_at)))
    def set_models(self, get_all_models):
        self._models_get_all = get_all_models

    # -- task registry (open_webui.tasks) ----------------------------
    async def create_task(self, redis, coro, id=None):
        task = asyncio.ensure_future(coro)
        self.tasks[id] = task
        return (None, task)

    async def stop_item_tasks(self, redis, chat_id):
        self.stopped.append(chat_id)
        task = self.tasks.get(chat_id)
        if task and not task.done():
            task.cancel()

    async def has_active_tasks(self, redis, chat_id):
        return chat_id in self.active

    # -- side table (chat_message) -----------------------------------
    def _side_table_rows(self, chat_id):
        if chat_id in self.no_side_table:
            return []
        # Built from the dual-write log, not the blob: a later write to the same message id
        # supersedes the earlier one. Ordered by created_at (== write order) so the direction
        # is self-consistent even if a side write ever revisits an old id after a newer one.
        latest = {}
        for cid, mid, data in self.message_upserts:
            if cid == chat_id:
                latest[mid] = data
        return sorted(latest.values(), key=lambda d: d.get("created_at", 0))


# --- the facades the real methods import ----------------------------------

class ChatForm:
    def __init__(self, chat=None):
        self.chat = chat or {}


class Chats:
    def __init__(self, host):
        self._host = host

    async def insert_new_chat(self, chat_id, user_id, chat_form, internal_meta=None):
        data = chat_form.chat if hasattr(chat_form, "chat") else dict(chat_form or {})
        c = self._host.add_chat(chat_id, user_id, meta=dict(internal_meta or {}), chat=dict(data))
        for mid, m in (data.get("history", {}).get("messages", {}) or {}).items():
            self._host._record_side(chat_id, mid, m)
        return c

    @contextlib.asynccontextmanager
    async def _chat_transaction(self, chat_id):
        c = self._host.chats.get(chat_id)
        # Only the parent (non-internal) write is the briefing path; `fail_post` simulates a
        # transient DB failure there without touching the child's turn appends.
        if self._host.fail_post and c is not None and not (c.meta or {}).get("internal"):
            self._host.fail_post -= 1
            raise RuntimeError("db down")
        yield (None, c)

    async def upsert_message_to_chat_by_id_and_message_id(self, chat_id, message_id, data):
        c = self._host.chats.get(chat_id)
        if c is None:
            return
        hist = c.chat.setdefault("history", {})
        msgs = hist.setdefault("messages", {})
        if message_id in msgs:
            msgs[message_id].update(data)
            # record the merged row, as production passes the merged saved_message to upsert_message
            self._host._record_side(chat_id, message_id, msgs[message_id])
            return
        # missing id: mirror production upsert_message_to_history (chats.py v0.12.3): the
        # parent is the payload's parentId, else a reverse childrenIds lookup; the role comes
        # from the payload, then the output, then the parent's role (default 'assistant');
        # currentId is repointed and the id is registered on the parent only when one exists.
        parent_id = data.get("parentId")
        if parent_id is None:
            for existing_id, existing in msgs.items():
                if message_id in (existing.get("childrenIds") or []):
                    parent_id = existing_id
                    break
        parent = msgs.get(parent_id) if parent_id is not None else None
        output = data.get("output") or []
        output_role = next((item.get("role") for item in output if isinstance(item, dict) and item.get("role")), None)
        role = data.get("role") or output_role
        if not role:
            parent_role = parent.get("role") if parent else None
            if parent_role == "user":
                role = "assistant"
            elif parent_role == "assistant":
                role = "user"
            else:
                role = "assistant"
        msg = dict(data, id=message_id, role=role, parentId=parent_id, childrenIds=[],
                   timestamp=data.get("timestamp") or int(time.time()))
        msgs[message_id] = msg
        _add_child_id_to_parent(msgs, parent_id, message_id)
        hist["currentId"] = message_id
        self._host._record_side(chat_id, message_id, msg)

    async def get_message_by_id_and_message_id(self, chat_id, message_id):
        c = self._host.chats.get(chat_id)
        if c is None:
            return None
        return c.chat.get("history", {}).get("messages", {}).get(message_id)

    async def get_message_metadata(self, chat_id, message_id, key):
        if key == "embeds":
            return self._host.embeds.get((chat_id, message_id))
        return None

    async def get_chat_by_id(self, chat_id):
        self._host.get_chat_calls += 1
        return self._host.chats.get(chat_id)


class ChatMessages:
    def __init__(self, host):
        self._host = host

    async def upsert_message(self, message_id, chat_id, user_id, data):
        self._host._record_side(chat_id, message_id, data)


class Users:
    def __init__(self, host):
        self._host = host

    async def get_user_by_id(self, user_id):
        return self._host.users.get(user_id)


class Config:
    def __init__(self, host):
        self._host = host

    async def get(self, key, default=None):
        if self._host.config_raise:
            raise RuntimeError("config down")
        return self._host.config.get(key, default)


class Groups:
    def __init__(self, host):
        self._host = host

    async def get_groups_by_member_id(self, user_id, include_inherited=False):
        return []


class _ModelObject:
    """Wrap an agent-model dict so the real `_fetch_agents` can read `.id`/`.meta`/`.params`."""

    def __init__(self, d):
        self.id = d["id"]
        self.base_model_id = d.get("base_model_id")
        self.meta = d.get("meta") or {}
        self.params = d.get("params") or {}
        self.is_active = d.get("is_active", True)


class Models:
    def __init__(self, host):
        self._host = host

    async def get_all_models(self):
        if self._host._models_get_all is None:
            return []
        out = self._host._models_get_all()
        if asyncio.iscoroutine(out):
            out = await out
        return [_ModelObject(m) for m in out]


class Sio:
    def __init__(self, host):
        self._host = host

    async def emit(self, event, data, room=None):
        self._host.sio_emits.append({"event": event, "data": data, "room": room})


# --- the DB stand-in (sqlalchemy + open_webui model tables) ----------------

class _Column:
    def __init__(self, name):
        self.name = name

    def __eq__(self, other):
        return _Pred(self.name, "eq", other)

    def in_(self, values):
        return _Pred(self.name, "in", values)

    def __getitem__(self, key):
        return _MetaNode(self.name, [key])

    def as_boolean(self):
        return self

    def as_string(self):
        return self
    def is_(self, value):
        return _Pred(self.name, "is", value)

    def desc(self):
        return _Ordered(self.name, True)

    def asc(self):
        return _Ordered(self.name, False)

    def __hash__(self):
        return hash(self.name)


class _Ordered:
    """Marks an order_by column with its direction, so a dropped .desc() is observable."""

    def __init__(self, name, desc):
        self.name, self.desc = name, desc


class _MetaNode:
    def __init__(self, col, path):
        self.col, self.path = col, path

    def __getitem__(self, key):
        return _MetaNode(self.col, self.path + [key])

    def as_boolean(self):
        return self

    def as_string(self):
        return self

    def is_(self, value):
        return _MetaPred(self.path, "is", value)

    def __eq__(self, other):
        return _MetaPred(self.path, "eq", other)


class _Pred:
    def __init__(self, col, op, value):
        self.col, self.op, self.value = col, op, value


class _MetaPred:
    def __init__(self, path, op, value):
        self.path, self.op, self.value = path, op, value


class _ChatTable:
    id = _Column("id")
    user_id = _Column("user_id")
    meta = _Column("meta")
    chat = _Column("chat")


class _ChatMessageTable:
    chat_id = _Column("chat_id")
    content = _Column("content")
    output = _Column("output")
    error = _Column("error")
    role = _Column("role")
    created_at = _Column("created_at")


class _Statement:
    def __init__(self, kind, columns, table, host):
        self.kind = kind
        self.columns = [c.name for c in columns]
        self.table = table
        self.host = host
        self.predicates = []
        self._order_desc = False
        self._limit = None
        self.order_by_cols = []    # [(column, desc)] — the real columns, not just whether desc exists
        self.set_values = {}
        self.for_update = False
        self.entity = None                 # update(entity): the ORM entity the UPDATE targets

    def where(self, *preds):
        self.predicates.extend(preds)
        return self

    def order_by(self, *cols):
        self.order_by_cols = [(c.name, c.desc) if isinstance(c, _Ordered) else (c.name, False) for c in cols]
        self._order_desc = any(d for _, d in self.order_by_cols)
        return self

    def limit(self, n):
        self._limit = n
        return self

    def with_for_update(self):
        self.for_update = True
        return self

    def values(self, **kw):
        # SQLAlchemy merges chained .values(); a single overwrite would let a second
        # call hide the first's columns from the meta-only guard.
        self.set_values.update(kw)
        return self

    # -- select -----------------------------------------------------
    def execute_select(self):
        if self.table == "chat_message":
            return self._select_chat_message()
        return self._select_chat()

    def _select_chat(self):
        host = self.host
        # read accounting: the one-chat meta read (id eq) vs the batched meta read (id in)
        if self.columns == ["id", "user_id", "meta"]:
            for p in self.predicates:
                if isinstance(p, _Pred) and p.col == "id":
                    if p.op == "in":
                        host.chat_metas_calls += 1
                        host.chat_metas_chunks.append(list(p.value))
                    elif p.op == "eq":
                        host.chat_meta_calls += 1
        rows = []
        for c in host.chats.values():
            if self._match_chat(c):
                rows.append(tuple(copy.deepcopy(getattr(c, col)) if col == "meta" else getattr(c, col) for col in self.columns))
        if self._order_desc:
            rows.reverse()
        if self._limit is not None:
            rows = rows[:self._limit]
        return rows

    def _match_chat(self, c):
        for p in self.predicates:
            if isinstance(p, _MetaPred):
                if not self._match_meta(c.meta, p):
                    return False
            elif isinstance(p, _Pred):
                if p.col == "id":
                    if p.op == "eq" and c.id != p.value:
                        return False
                    if p.op == "in" and c.id not in p.value:
                        return False
        return True

    @staticmethod
    def _match_meta(meta, p):
        node = meta
        for key in p.path:
            if not isinstance(node, dict) or key not in node:
                return False
            node = node[key]
        if p.op == "is":
            return node is p.value
        if p.op == "eq":
            return node == p.value
        return True

    def _select_chat_message(self):
        host = self.host
        chat_id = None
        roles = None
        for p in self.predicates:
            if isinstance(p, _Pred):
                if p.col == "chat_id" and p.op == "eq":
                    chat_id = p.value
                if p.col == "role" and p.op == "in":
                    roles = p.value
        rows = []
        if chat_id is not None:
            host.side_table_reads += 1
            for m in host._side_table_rows(chat_id):
                if roles is not None and m.get("role") not in roles:
                    continue
                rows.append((m.get("content"), m.get("output"), m.get("error"),
                             m.get("role"), m.get("created_at", 0)))
        if self._order_desc:
            rows.reverse()
        if self._limit is not None:
            rows = rows[:self._limit]
        return rows

    # -- update -----------------------------------------------------
    def execute_update(self):
        host = self.host
        chat_id = None
        for p in self.predicates:
            if isinstance(p, _Pred) and p.col == "id" and p.op == "eq":
                chat_id = p.value
        if chat_id is None:
            raise RuntimeError("fx_host: update without a chat-id predicate")
        extra = set(self.set_values) - {"meta"}
        if extra:
            raise RuntimeError(f"fx_host: update writes a non-meta column {sorted(extra)}; "
                               "the meta-only design must not touch the blob")
        c = host.chats.get(chat_id)
        if c is None:
            raise RuntimeError(f"fx_host: update for unknown chat {chat_id!r}")
        c.meta = self.set_values["meta"]


class _Session:
    def __init__(self, host):
        self.host = host

    async def execute(self, stmt):
        self.host.statements.append(stmt)
        if stmt.kind == "select":
            return _Result(stmt.execute_select())
        stmt.execute_update()
        return _Result([])

    async def commit(self):
        self.host.commits += 1


class _Result:
    def __init__(self, rows):
        self._rows = list(rows)

    def first(self):
        return self._rows[0] if self._rows else None

    def one_or_none(self):
        return self._rows[0] if self._rows else None

    def all(self):
        return list(self._rows)


def get_message_list(msgs, leaf):
    """Walk from ``leaf`` up through ``parentId`` and return the branch oldest-first."""
    out, node = [], leaf
    while node is not None and node in msgs:
        out.append(msgs[node])
        node = msgs[node].get("parentId")
    return list(reversed(out))


# --- module installation ---------------------------------------------------

def _make_build_request(host):
    async def _build_request(req, user_id, internal=False):
        host.build_request_internal = internal
        return types.SimpleNamespace(state=types.SimpleNamespace(max_tool_call_iterations=0,
                                                                 chat_context=None))
    return _build_request


def _make_process_pending(host):
    async def process_pending_internal_messages(request, chat_id, owner, snapshot):
        host.wake_calls.append({"chat_id": chat_id, "owner": owner, "snapshot": snapshot})
    return process_pending_internal_messages


def _make_has_access(host):
    async def has_connection_access(user, connection, group_ids=None):
        return connection.get("_accessible", True)
    return has_connection_access


def _make_ctx_available(host):
    def terminal_context_available(connection, context):
        return connection.get("_ctx", True)
    return terminal_context_available


def _make_get_db_context(host):
    @contextlib.asynccontextmanager
    async def get_async_db_context(db=None):
        yield _Session(host)
    return get_async_db_context


_MODULE_NAMES = (
    "sqlalchemy", "sqlalchemy.orm", "sqlalchemy.orm.attributes",
    "open_webui", "open_webui.models", "open_webui.models.chats", "open_webui.models.users",
    "open_webui.models.config", "open_webui.models.groups", "open_webui.models.chat_messages",
    "open_webui.models.models", "open_webui.utils", "open_webui.utils.subagents",
    "open_webui.utils.access_control", "open_webui.utils.terminals", "open_webui.utils.misc",
    "open_webui.socket", "open_webui.socket.main", "open_webui.tasks",
    "open_webui.internal", "open_webui.internal.db",
)
_saved: dict = {}


def install(host):
    """Install ``host``'s stubs in ``sys.modules``. Call once per host."""
    for name in _MODULE_NAMES:
        # first-save-wins: re-installing must not record a previous host's fake as the original
        _saved.setdefault(name, sys.modules.get(name))
    # --- sqlalchemy (installed, so override) ---
    sa = types.ModuleType("sqlalchemy")
    sa_orm = types.ModuleType("sqlalchemy.orm")
    sa_orm_attrs = types.ModuleType("sqlalchemy.orm.attributes")

    def select(*columns):
        cols = [c.name for c in columns]
        table = "chat_message" if ("created_at" in cols or "content" in cols) else "chat"
        return _Statement("select", list(columns), table, host)

    def update(entity):
        s = _Statement("update", [], "chat", host)
        s.entity = entity
        return s
    sa.select = select
    sa.update = update
    sa_orm.attributes = sa_orm_attrs
    sa_orm_attrs.flag_modified = (
        lambda obj, attr: host.flag_modified_calls.append((getattr(obj, "id", None), attr)))
    sa.orm = sa_orm
    sys.modules["sqlalchemy"] = sa
    sys.modules["sqlalchemy.orm"] = sa_orm
    sys.modules["sqlalchemy.orm.attributes"] = sa_orm_attrs

    # --- open_webui package tree (not installed) ---
    owui = types.ModuleType("open_webui")
    owui_models = types.ModuleType("open_webui.models")
    owui_utils = types.ModuleType("open_webui.utils")
    owui_socket = types.ModuleType("open_webui.socket")
    owui_internal = types.ModuleType("open_webui.internal")

    m_chats = types.ModuleType("open_webui.models.chats")
    m_chats.Chat = _ChatTable
    m_chats.Chats = Chats(host)
    m_chats.ChatForm = ChatForm

    m_users = types.ModuleType("open_webui.models.users")
    m_users.Users = Users(host)

    m_config = types.ModuleType("open_webui.models.config")
    m_config.Config = Config(host)

    m_groups = types.ModuleType("open_webui.models.groups")
    m_groups.Groups = Groups(host)

    m_cmsg = types.ModuleType("open_webui.models.chat_messages")
    m_cmsg.ChatMessage = _ChatMessageTable
    m_cmsg.ChatMessages = ChatMessages(host)

    m_models = types.ModuleType("open_webui.models.models")
    m_models.Models = Models(host)

    u_subagents = types.ModuleType("open_webui.utils.subagents")
    u_subagents._build_request = _make_build_request(host)
    u_subagents.process_pending_internal_messages = _make_process_pending(host)

    u_access = types.ModuleType("open_webui.utils.access_control")
    u_access.has_connection_access = _make_has_access(host)

    u_terminals = types.ModuleType("open_webui.utils.terminals")
    u_terminals.terminal_context_available = _make_ctx_available(host)

    u_misc = types.ModuleType("open_webui.utils.misc")
    u_misc.get_message_list = get_message_list

    s_main = types.ModuleType("open_webui.socket.main")
    s_main.sio = Sio(host)

    tasks_mod = types.ModuleType("open_webui.tasks")
    tasks_mod.create_task = host.create_task
    tasks_mod.stop_item_tasks = host.stop_item_tasks
    tasks_mod.has_active_tasks = host.has_active_tasks

    i_db = types.ModuleType("open_webui.internal.db")
    i_db.get_async_db_context = _make_get_db_context(host)

    # wire up the package tree
    owui.models = owui_models
    owui.utils = owui_utils
    owui.socket = owui_socket
    owui.internal = owui_internal
    owui_models.chats = m_chats
    owui_models.users = m_users
    owui_models.config = m_config
    owui_models.groups = m_groups
    owui_models.chat_messages = m_cmsg
    owui_models.models = m_models
    owui_utils.subagents = u_subagents
    owui_utils.access_control = u_access
    owui_utils.terminals = u_terminals
    owui_utils.misc = u_misc
    owui_socket.main = s_main
    owui_internal.db = i_db

    sys.modules["open_webui"] = owui
    sys.modules["open_webui.models"] = owui_models
    sys.modules["open_webui.models.chats"] = m_chats
    sys.modules["open_webui.models.users"] = m_users
    sys.modules["open_webui.models.config"] = m_config
    sys.modules["open_webui.models.groups"] = m_groups
    sys.modules["open_webui.models.chat_messages"] = m_cmsg
    sys.modules["open_webui.models.models"] = m_models
    sys.modules["open_webui.utils"] = owui_utils
    sys.modules["open_webui.utils.subagents"] = u_subagents
    sys.modules["open_webui.utils.access_control"] = u_access
    sys.modules["open_webui.utils.terminals"] = u_terminals
    sys.modules["open_webui.utils.misc"] = u_misc
    sys.modules["open_webui.socket"] = owui_socket
    sys.modules["open_webui.socket.main"] = s_main
    sys.modules["open_webui.tasks"] = tasks_mod
    sys.modules["open_webui.internal"] = owui_internal
    sys.modules["open_webui.internal.db"] = i_db


def uninstall():
    """Restore whatever ``install`` clobbered, including a real ``sqlalchemy`` if present."""
    for name in _MODULE_NAMES:
        old = _saved.pop(name, None)
        if old is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = old
