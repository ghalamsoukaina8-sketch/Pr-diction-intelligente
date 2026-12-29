"""Tab-local browser handle. API credentials never leave the Streamlit server."""
import secrets
import threading
import time

import streamlit as st


class Sessions:
    def __init__(self):
        self.entries = {}
        self.lock = threading.Lock()

    def lookup(self, key):
        with self.lock:
            now = time.monotonic()
            for expired in [k for k, (end, _) in self.entries.items() if end <= now]:
                del self.entries[expired]
            if isinstance(key, str) and key in self.entries:
                return self.entries[key][1]
            return None

    def create(self, client):
        key = secrets.token_urlsafe(32)
        with self.lock:
            if len(self.entries) >= 1024:
                del self.entries[next(iter(self.entries))]
            self.entries[key] = (time.monotonic() + 86400, client)
        return key

    def remove(self, key):
        with self.lock:
            self.entries.pop(key, None)


@st.cache_resource
def sessions():
    return Sessions()


storage = st.components.v2.component(
    "estate_tab_storage",
    js="""
    export default function({data, setStateValue}) {
        const key = "estate.session.v1";
        try {
            if (data === null) {
                setStateValue("handle", sessionStorage.getItem(key) || "");
            } else if (data) {
                sessionStorage.setItem(key, data);
            } else {
                sessionStorage.removeItem(key);
            }
        } catch {
            setStateValue("blocked", true);
        }
    }
    """,
)


def resume():
    state = st.session_state
    result = storage(data=state.get("tab_handle"), key="estate_storage", height=0)
    if result.get("blocked"):
        st.warning("Stockage du navigateur indisponible. Une actualisation fermera la session.")
        state.setdefault("tab_handle", "")
    if "tab_handle" not in state:
        handle = result.get("handle")
        if handle is None:
            st.stop()
        client = sessions().lookup(handle)
        state.tab_handle = handle if client is not None else ""
        if client is not None:
            state.api = client
            state.restoring = True


def forget():
    sessions().remove(st.session_state.get("tab_handle"))
    st.session_state.tab_handle = ""
    st.session_state.pop("api", None)
    st.session_state.pop("restoring", None)
