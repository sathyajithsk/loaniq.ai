"""Streamlit version helper. Streamlit 1.50+ replaces use_container_width=True with width="stretch" (the old argument is deprecated)."""
from __future__ import annotations

import streamlit as st


def _modern() -> bool:
    try:
        major, minor = (int(x) for x in str(getattr(st, "__version__", "0.0")).split(".")[:2])
        return (major, minor) >= (1, 50)
    except Exception:
        return False


def stretch(fn=None) -> dict:
    """Usage:  st.button("Go", **stretch(st.button))  - works on old and new Streamlit."""
    return {"width": "stretch"} if _modern() else {"use_container_width": True}
