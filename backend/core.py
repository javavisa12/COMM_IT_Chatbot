"""Per-browser chat state, upload paths, and the active knowledge context.

Every browser gets its own ChatSession: pending YES actions, the last work-order
list, conversation memory and uploaded files. The session is chosen per request
by SessionMiddleware (backend/session_middleware.py) through a context variable,
so code keeps using the old module-level names and still sees only the caller's
state:

    core.SESSION_FILES, core.RECENT_MESSAGES        list-like, current session
    core.CHAT_SUMMARY, core.ACTIVE_CONTEXT_ID       current session's values
    core.SessionDict("pending_actions")             dict-like, current session

Outside a request (tests, scripts, schedulers) everything goes to one
"local" session, so single-user behaviour is unchanged.
"""

import contextvars
import hashlib
import os
import sys
import threading
import time
import types
import uuid
from collections.abc import MutableMapping, MutableSequence


CHAT_DIR = "chats"
UPLOAD_DIR = "uploads"
MAX_RECENT_MESSAGES = 6
SESSION_IDLE_SECONDS = int(os.getenv("CHAT_SESSION_IDLE_HOURS", "12") or 12) * 3600
LOCAL_SESSION_ID = "local"

os.makedirs(CHAT_DIR, exist_ok=True)
os.makedirs(UPLOAD_DIR, exist_ok=True)


class ChatSession:
    """Everything one browser's conversation needs between requests."""

    def __init__(self, session_id):
        self.id = session_id
        # Short, non-reversible key for names stored on disk (context ids, upload
        # folder): the session id itself works like a password, so never store it.
        self.key = hashlib.sha256(f"chat-session:{session_id}".encode()).hexdigest()[:16]
        self.files = []
        self.context_id = self.new_context_id()
        self.summary = ""
        self.recent = []
        self.messages_since_summary = 0
        self.dicts = {}
        self.last_seen = time.monotonic()

    def new_context_id(self):
        return f"{self.key}:{uuid.uuid4()}"

    @property
    def upload_dir(self):
        return os.path.join(UPLOAD_DIR, self.key)

    def dict(self, name):
        return self.dicts.setdefault(name, {})


_SESSIONS = {}
_SESSIONS_LOCK = threading.Lock()
_CURRENT = contextvars.ContextVar("chat_session_id", default=LOCAL_SESSION_ID)


def _prune(now):
    for session_id, session in list(_SESSIONS.items()):
        if session_id != LOCAL_SESSION_ID and now - session.last_seen > SESSION_IDLE_SECONDS:
            del _SESSIONS[session_id]


def get_session(session_id):
    """The ChatSession for an id, created on first use."""
    now = time.monotonic()
    with _SESSIONS_LOCK:
        session = _SESSIONS.get(session_id)
        if session is None:
            _prune(now)
            session = _SESSIONS[session_id] = ChatSession(session_id)
        session.last_seen = now
        return session


def current_session():
    return get_session(_CURRENT.get())


def activate_session(session_id):
    """Make session_id current for this request; returns a token for reset()."""
    get_session(session_id)
    return _CURRENT.set(session_id)


def deactivate_session(token):
    _CURRENT.reset(token)


def session_count():
    with _SESSIONS_LOCK:
        return sum(1 for session_id in _SESSIONS if session_id != LOCAL_SESSION_ID)


class SessionList(MutableSequence):
    """A list that is really the current session's list `attribute`."""

    def __init__(self, attribute):
        self._attribute = attribute

    def _list(self):
        return getattr(current_session(), self._attribute)

    def __getitem__(self, index):
        return self._list()[index]

    def __setitem__(self, index, value):
        self._list()[index] = value

    def __delitem__(self, index):
        del self._list()[index]

    def __len__(self):
        return len(self._list())

    def insert(self, index, value):
        self._list().insert(index, value)

    def __eq__(self, other):
        return list(self._list()) == list(other)

    def __repr__(self):
        return repr(self._list())


class SessionDict(MutableMapping):
    """A dict that is really the current session's dict `name`."""

    def __init__(self, name):
        self._name = name

    def _dict(self):
        return current_session().dict(self._name)

    def __getitem__(self, key):
        return self._dict()[key]

    def __setitem__(self, key, value):
        self._dict()[key] = value

    def __delitem__(self, key):
        del self._dict()[key]

    def __iter__(self):
        return iter(list(self._dict()))

    def __len__(self):
        return len(self._dict())

    def __repr__(self):
        return repr(self._dict())


SESSION_FILES = SessionList("files")
RECENT_MESSAGES = SessionList("recent")


class _CoreModule(types.ModuleType):
    """Routes core.CHAT_SUMMARY / core.ACTIVE_CONTEXT_ID to the current session.

    Deleting one (unittest.mock.patch does that on exit) resets it to a fresh value.
    """

    @property
    def CHAT_SUMMARY(self):
        return current_session().summary

    @CHAT_SUMMARY.setter
    def CHAT_SUMMARY(self, value):
        current_session().summary = value

    @CHAT_SUMMARY.deleter
    def CHAT_SUMMARY(self):
        current_session().summary = ""

    @property
    def ACTIVE_CONTEXT_ID(self):
        return current_session().context_id

    @ACTIVE_CONTEXT_ID.setter
    def ACTIVE_CONTEXT_ID(self, value):
        current_session().context_id = value

    @ACTIVE_CONTEXT_ID.deleter
    def ACTIVE_CONTEXT_ID(self):
        session = current_session()
        session.context_id = session.new_context_id()


sys.modules[__name__].__class__ = _CoreModule


def reset_chat_state(clear_knowledge=True):
    """Reset this session's conversation; optionally drop its indexed files."""

    session = current_session()
    old_key = session.key
    session.files.clear()
    session.context_id = session.new_context_id()
    session.recent.clear()
    session.summary = ""
    session.messages_since_summary = 0

    if clear_knowledge:
        try:
            from backend.services.rag_service import clear_session_knowledge
            clear_session_knowledge(old_key)
        except Exception as error:
            print("RESET RAG ERROR:", error)
