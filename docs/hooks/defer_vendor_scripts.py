"""Keep docs-only downloads off the landing page without changing other pages."""

from __future__ import annotations

import re
from typing import Any

# The factory needs none of the CDN libraries. Even idle prefetches compete
# with the hero on slow connections. The search worker starts on first use.
_SCRIPT = re.compile(
    r'<script\b[^>]*\bsrc="(?:https?://[^"]+|search/main\.js|'
    r'js/(?:toc|sidebar|slider|mermaid-init-v2|sortable-tables|video-autoplay|carousel|'
    r'lightbox|version-switcher|copy-page|build-info|icon-inject|mkdocstrings)\.js)"[^>]*>\s*</script>'
)
_STYLESHEET = re.compile(
    r'<link\b(?=[^>]*\brel="stylesheet")[^>]*\bhref="https?://[^"]+"[^>]*/?>'
)


def defer(html: str) -> str:
    """Remove vendor assets and the eager search bootstrap from the rendered page."""
    return _STYLESHEET.sub("", _SCRIPT.sub("", html))


def on_post_page(output: str, page: Any, **_: Any) -> str:
    if page.meta.get("defer_vendor_scripts"):
        return defer(output)
    return output
