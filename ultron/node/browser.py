"""Interactive Playwright Chrome browser controller running on a dedicated worker thread."""

from __future__ import annotations

import concurrent.futures
import queue
import re
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from ultron.logging_setup import get_logger

log = get_logger("ultron.browser")

_FRIENDLY_SITES: Dict[str, str] = {
    "youtube.com": "YouTube",
    "music.youtube.com": "YouTube Music",
    "google.com": "Google",
    "mail.google.com": "Gmail",
    "github.com": "GitHub",
    "open.spotify.com": "Spotify",
    "reddit.com": "Reddit",
    "wikipedia.org": "Wikipedia",
    "x.com": "X",
    "twitter.com": "X",
}

_KEY_ALIASES: Dict[str, str] = {
    "ctrl": "Control",
    "control": "Control",
    "alt": "Alt",
    "shift": "Shift",
    "win": "Meta",
    "meta": "Meta",
    "cmd": "Meta",
    "enter": "Enter",
    "return": "Enter",
    "esc": "Escape",
    "escape": "Escape",
    "space": "Space",
    "spacebar": "Space",
    "tab": "Tab",
    "backspace": "Backspace",
    "delete": "Delete",
    "del": "Delete",
    "up": "ArrowUp",
    "arrowup": "ArrowUp",
    "down": "ArrowDown",
    "arrowdown": "ArrowDown",
    "left": "ArrowLeft",
    "arrowleft": "ArrowLeft",
    "right": "ArrowRight",
    "arrowright": "ArrowRight",
    "pgup": "PageUp",
    "pageup": "PageUp",
    "pgdn": "PageDown",
    "pagedown": "PageDown",
    "home": "Home",
    "end": "End",
}

_DOM_SNAPSHOT_JS = """(maxText) => {
  const prev = document.querySelectorAll('[data-ultron-idx]');
  for (const el of prev) el.removeAttribute('data-ultron-idx');

  const vh = window.innerHeight || 800;
  const vw = window.innerWidth || 1280;
  const scrollTop = window.scrollY || document.documentElement.scrollTop || 0;
  const scrollMax = Math.max(1, (document.documentElement.scrollHeight || vh) - vh);
  const scrollPct = Math.min(100, Math.max(0, Math.round((scrollTop / scrollMax) * 100)));

  const selector = [
    'a[href]',
    'button',
    'input:not([type="hidden"])',
    'textarea',
    'select',
    '[role="button"]',
    '[role="link"]',
    '[role="tab"]',
    '[role="menuitem"]',
    '[role="checkbox"]',
    '[role="combobox"]',
    '[role="textbox"]',
    '[contenteditable="true"]',
    'summary'
  ].join(',');

  const raw = Array.from(document.querySelectorAll(selector));
  const elements = [];
  const seenRects = new Set();

  for (const el of raw) {
    if (elements.length >= 32) break;
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity || '1') < 0.05) {
      continue;
    }
    const r = el.getBoundingClientRect();
    if (r.width < 8 || r.height < 8) continue;
    if (r.bottom < -120 || r.top > vh + 220 || r.right < 0 || r.left > vw + 50) continue;

    // Avoid duplicate nested interactive controls occupying identical bounds
    const sig = `${Math.round(r.left / 4)}:${Math.round(r.top / 4)}:${Math.round(r.width / 8)}`;
    if (seenRects.has(sig)) continue;

    const aria = (el.getAttribute('aria-label') || '').trim();
    const titleAttr = (el.getAttribute('title') || '').trim();
    const placeholder = (el.getAttribute('placeholder') || '').trim();
    const inner = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
    const val = (el.value !== undefined && el.tagName !== 'BUTTON') ? String(el.value || '').trim() : '';
    const alt = (el.querySelector('img')?.getAttribute('alt') || '').trim();
    let label = aria || inner || placeholder || titleAttr || alt || (el.getAttribute('name') || '').trim();
    if (!label && el.tagName === 'INPUT') label = el.type || 'input';
    if (!label) continue;
    if (label.length > 78) label = label.slice(0, 75) + '...';

    seenRects.add(sig);
    const idx = elements.length + 1;
    el.setAttribute('data-ultron-idx', String(idx));

    const tag = el.tagName.toLowerCase();
    const role = (el.getAttribute('role') || '').trim();
    const kind = role || (tag === 'input' ? `input[${el.type || 'text'}]` : tag === 'a' ? 'link' : tag);
    elements.push({
      id: idx,
      kind,
      label,
      value: val ? val.slice(0, 40) : '',
      placeholder: placeholder ? placeholder.slice(0, 40) : '',
    });
  }

  const root = document.querySelector('main, article, #contents, [role="main"]') || document.body;
  let bodyText = (root ? (root.innerText || '') : '').replace(/\\n{3,}/g, '\\n\\n').replace(/[ \\t]+/g, ' ').trim();
  if (bodyText.length > maxText) bodyText = bodyText.slice(0, maxText) + '...';

  return {
    url: window.location.href,
    title: document.title || '',
    scrollPct,
    elements,
    text: bodyText,
  };
}"""


def normalize_url_or_query(raw: str) -> str:
    """Convert a domain, URL, or plain query into an actionable HTTP/HTTPS URL."""
    val = (raw or "").strip()
    if not val:
        return "https://www.google.com"
    if val.startswith(("http://", "https://", "about:", "data:")):
        return val
    low = val.lower()
    if low.startswith("localhost") or ("." in val and " " not in val):
        return "https://" + val
    return "https://www.google.com/search?q=" + urllib.parse.quote(val)


def friendly_site_name(url: str) -> str:
    host = urllib.parse.urlparse(url).netloc.removeprefix("www.").lower()
    return _FRIENDLY_SITES.get(host, host or "page")


def resolve_youtube_top_video(query: str) -> str:
    """Resolve the top YouTube watch URL for a query (falls back cleanly to search URL)."""
    q = (query or "").strip()
    search_url = f"https://www.youtube.com/results?search_query={urllib.parse.quote(q)}"
    if not q:
        return "https://www.youtube.com"
    try:
        req = urllib.request.Request(
            search_url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
        )
        with urllib.request.urlopen(req, timeout=4.0) as resp:
            html = resp.read(500_000).decode("utf-8", errors="ignore")
        m = re.search(r'"videoId":"([A-Za-z0-9_-]{11})"', html)
        if m:
            return f"https://www.youtube.com/watch?v={m.group(1)}&autoplay=1"
    except Exception:
        pass
    return search_url


def _normalize_key_combo(key: str) -> str:
    parts = [p.strip() for p in (key or "").replace(" ", "").split("+") if p.strip()]
    if not parts:
        return "Enter"
    mapped = [_KEY_ALIASES.get(p.lower(), p if len(p) == 1 else p.capitalize()) for p in parts]
    return "+".join(mapped)


def _cdp_reachable(cdp_url: str) -> bool:
    if not cdp_url:
        return False
    try:
        endpoint = cdp_url.rstrip("/") + "/json/version"
        with urllib.request.urlopen(endpoint, timeout=0.6) as resp:
            return resp.status == 200
    except Exception:
        return False


class BrowserController:
    """Persistent, visible real-Chrome controller backed by Playwright on a dedicated thread."""

    def __init__(
        self,
        profile_dir: Path,
        *,
        channel: str = "chrome",
        cdp_url: str = "http://127.0.0.1:9222",
        headless: bool = False,
        on_bring_front: Optional[Callable[[], None]] = None,
    ):
        self.profile_dir = Path(profile_dir)
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self.channel = channel
        self.cdp_url = cdp_url.strip()
        self.headless = headless
        self.on_bring_front = on_bring_front

        self._q: "queue.Queue[Optional[tuple[Callable[[], Any], concurrent.futures.Future]]]" = queue.Queue()
        self._thread = threading.Thread(target=self._worker_main, name="ultron-browser", daemon=True)
        self._thread.start()

        # Worker-thread-only Playwright state
        self._pw = None
        self._browser = None
        self._context = None
        self._active_page = None
        self._attached_cdp = False
        self._closing = False

    def _worker_main(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                self._teardown_on_worker()
                break
            fn, fut = item
            if fut.set_running_or_notify_cancel():
                try:
                    res = fn()
                    fut.set_result(res)
                except Exception as exc:
                    fut.set_exception(exc)

    def _call(self, fn: Callable[[], Any], timeout: float = 35.0) -> Any:
        if self._closing:
            raise RuntimeError("Browser controller is shutting down.")
        fut: concurrent.futures.Future = concurrent.futures.Future()
        self._q.put((fn, fut))
        return fut.result(timeout=timeout)

    def has_active_session(self) -> bool:
        try:
            return bool(self._call(lambda: len(self._alive_pages()) > 0, timeout=3.0))
        except Exception:
            return False

    def dispatch(self, action: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Run a high-level interactive browser action and return structured state + summary."""
        act = (action or "inspect").strip().lower()
        p = params or {}
        return self._call(lambda: self._dispatch_on_worker(act, p))

    def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._q.put(None)
        self._thread.join(timeout=4.0)

    # --- Worker Thread Internals ---

    def _alive_pages(self) -> List[Any]:
        if self._context is None:
            return []
        pages = []
        for pg in list(self._context.pages):
            try:
                if not pg.is_closed():
                    pages.append(pg)
            except Exception:
                pass
        return pages

    def _ensure_page(self) -> Any:
        pages = self._alive_pages()
        if pages:
            if self._active_page not in pages:
                self._active_page = pages[-1]
            return self._active_page

        if self._pw is None:
            from playwright.sync_api import sync_playwright

            self._pw = sync_playwright().start()

        # 1. Attach to running Chrome with remote debugging enabled if available
        if not self.headless and _cdp_reachable(self.cdp_url):
            try:
                self._browser = self._pw.chromium.connect_over_cdp(self.cdp_url)
                contexts = self._browser.contexts
                self._context = contexts[0] if contexts else self._browser.new_context(no_viewport=True)
                self._attached_cdp = True
                self._hook_context(self._context)
                pages = self._alive_pages()
                self._active_page = pages[-1] if pages else self._context.new_page()
                log.info("Attached to live Chrome via CDP at %s", self.cdp_url)
                return self._active_page
            except Exception as exc:
                log.debug("CDP attach at %s skipped: %s", self.cdp_url, exc)

        # 2. Launch visible Chrome/Edge with persistent profile so logins/history stay intact
        args = ["--no-first-run", "--no-default-browser-check"]
        if not self.headless:
            args.extend(["--start-maximized", "--remote-debugging-port=9222"])

        channels: List[Optional[str]] = []
        for ch in (self.channel, "chrome", "msedge", None):
            if ch not in channels:
                channels.append(ch)

        last_err: Optional[Exception] = None
        for idx, ch in enumerate(channels):
            profile = self.profile_dir if idx == 0 else (self.profile_dir.parent / f"chrome_profile_alt_{ch or 'chromium'}")
            profile.mkdir(parents=True, exist_ok=True)
            try:
                kwargs: Dict[str, Any] = {
                    "headless": self.headless,
                    "args": args,
                    "ignore_default_args": ["--enable-automation"],
                    "no_viewport": not self.headless,
                }
                if ch:
                    kwargs["channel"] = ch
                self._context = self._pw.chromium.launch_persistent_context(str(profile), **kwargs)
                self._attached_cdp = False
                self._hook_context(self._context)
                pages = self._alive_pages()
                self._active_page = pages[0] if pages else self._context.new_page()
                log.info("Launched persistent browser channel=%s profile=%s", ch or "chromium", profile.name)
                return self._active_page
            except Exception as exc:
                last_err = exc
                log.debug("Browser launch failed for channel=%s: %s", ch, exc)

        raise RuntimeError(f"Unable to launch Chrome/Edge via Playwright: {last_err}")

    def _hook_context(self, context: Any) -> None:
        def _on_page(new_pg: Any) -> None:
            self._active_page = new_pg

        try:
            context.on("page", _on_page)
        except Exception:
            pass

    def _bring_to_front(self, page: Any) -> None:
        try:
            page.bring_to_front()
        except Exception:
            pass
        if self.on_bring_front and not self.headless:
            try:
                self.on_bring_front()
            except Exception:
                pass

    def _wait_settle(self, page: Any, pause_sec: float = 0.4) -> None:
        try:
            page.wait_for_load_state("domcontentloaded", timeout=3500)
        except Exception:
            pass
        if pause_sec > 0:
            time.sleep(pause_sec)
        # Follow newly spawned popup tab if one appeared
        pages = self._alive_pages()
        if pages and self._active_page not in pages:
            self._active_page = pages[-1]

    def _find_tab(self, needle: str) -> Optional[Any]:
        q = needle.strip().lower()
        for pg in self._alive_pages():
            try:
                title = (pg.title() or "").lower()
                url = (pg.url or "").lower()
                if q in title or q in url:
                    return pg
            except Exception:
                pass
        return None

    def _snapshot(self, page: Any, *, prefix: str = "", read_full: bool = False) -> Dict[str, Any]:
        max_text = 2600 if read_full else 450
        try:
            data = page.evaluate(_DOM_SNAPSHOT_JS, max_text)
        except Exception as exc:
            return {
                "url": getattr(page, "url", ""),
                "title": "",
                "tabs": [],
                "elements": [],
                "message": f"{prefix + ' ' if prefix else ''}Page loaded (DOM snapshot retry needed: {exc}).",
            }

        pages = self._alive_pages()
        tabs = []
        tab_lines = []
        for idx, pg in enumerate(pages):
            try:
                t_title = (pg.title() or pg.url or "tab").strip()[:48]
                t_url = pg.url or ""
            except Exception:
                t_title, t_url = "tab", ""
            is_act = pg == page
            tabs.append({"index": idx, "title": t_title, "url": t_url, "active": is_act})
            mark = "*" if is_act else " "
            tab_lines.append(f"[{idx}{mark}] {t_title}")

        elem_lines = []
        for el in data.get("elements", []):
            desc = f"[{el['id']}] {el['kind']} \"{el['label']}\""
            if el.get("value"):
                desc += f" value=\"{el['value']}\""
            elif el.get("placeholder") and el["placeholder"] != el["label"]:
                desc += f" placeholder=\"{el['placeholder']}\""
            elem_lines.append(desc)

        parts = []
        if prefix:
            parts.append(prefix)
        parts.append(f"Title: {data.get('title') or '(untitled)'} | Site: {friendly_site_name(data.get('url', ''))} | Scroll: {data.get('scrollPct', 0)}%")
        parts.append(f"URL: {data.get('url', '')}")
        if tab_lines:
            parts.append("Open Tabs: " + " | ".join(tab_lines))
        if elem_lines:
            parts.append("Interactive Elements:\n" + "\n".join(elem_lines))
        else:
            parts.append("Interactive Elements: (none detected in current viewport)")
        if data.get("text"):
            parts.append("Visible Text:\n" + data["text"])

        return {
            "url": data.get("url", ""),
            "title": data.get("title", ""),
            "scroll_pct": data.get("scrollPct", 0),
            "tabs": tabs,
            "elements": data.get("elements", []),
            "text": data.get("text", ""),
            "message": "\n".join(parts),
        }

    def _resolve_click_target(self, page: Any, element_id: Optional[int], text: str) -> Any:
        if element_id is not None:
            loc = page.locator(f'[data-ultron-idx="{int(element_id)}"]')
            if loc.count() > 0:
                return loc.first
            if not text:
                raise RuntimeError(
                    f"Element [{element_id}] is not in the current viewport snapshot. Call inspect first."
                )
        q = (text or "").strip()
        if not q:
            raise RuntimeError("Specify element_id or visible text to click.")
        for locator in (
            page.get_by_role("button", name=q),
            page.get_by_role("link", name=q),
            page.get_by_role("tab", name=q),
            page.get_by_text(q, exact=False),
        ):
            try:
                if locator.count() > 0:
                    return locator.first
            except Exception:
                pass
        raise RuntimeError(f"Could not find a visible element matching '{q}'.")

    def _resolve_input_target(self, page: Any, element_id: Optional[int], target: str) -> Any:
        if element_id is not None:
            loc = page.locator(f'[data-ultron-idx="{int(element_id)}"]')
            if loc.count() > 0:
                return loc.first
        q = (target or "").strip()
        if q:
            for locator in (
                page.get_by_placeholder(q, exact=False),
                page.get_by_label(q, exact=False),
                page.get_by_role("searchbox", name=q),
                page.get_by_role("textbox", name=q),
            ):
                try:
                    if locator.count() > 0:
                        return locator.first
                except Exception:
                    pass
        # Default fallback: first visible search box or focused/visible text input
        for sel in (
            'input[type="search"]:visible',
            'input[name="search_query"]:visible',
            'textarea:visible',
            'input[type="text"]:visible',
            '[contenteditable="true"]:visible',
        ):
            loc = page.locator(sel)
            if loc.count() > 0:
                return loc.first
        raise RuntimeError("Could not find an input box to type into. Inspect the page first.")

    def _dispatch_on_worker(self, action: str, p: Dict[str, Any]) -> Dict[str, Any]:
        if action in {"inspect", "read_page"}:
            page = self._ensure_page()
            if p.get("tab_index") is not None:
                pages = self._alive_pages()
                idx = int(p["tab_index"])
                if 0 <= idx < len(pages):
                    page = pages[idx]
                    self._active_page = page
            elif p.get("query"):
                found = self._find_tab(str(p["query"]))
                if found:
                    page = found
                    self._active_page = page
            self._bring_to_front(page)
            return self._snapshot(page, read_full=(action == "read_page"))

        if action in {"open", "navigate", "goto", "new_tab"}:
            page = self._ensure_page()
            url = normalize_url_or_query(str(p.get("url", "")))
            host = urllib.parse.urlparse(url).netloc.removeprefix("www.").lower()
            is_root_open = action == "open" and urllib.parse.urlparse(url).path in {"", "/"} and not urllib.parse.urlparse(url).query
            force_new = action == "new_tab" or bool(p.get("new_tab", False))

            if is_root_open and not force_new and host:
                existing = self._find_tab(host)
                if existing is not None:
                    self._active_page = existing
                    self._bring_to_front(existing)
                    snap = self._snapshot(existing, prefix=f"Switched to existing {friendly_site_name(url)} tab.")
                    snap["friendly"] = f"Switched to {friendly_site_name(url)}."
                    return snap

            if force_new or (page.url and page.url != "about:blank" and action == "new_tab"):
                page = self._context.new_page()
                self._active_page = page
            elif page.url == "about:blank" or not force_new:
                # Reuse blank or current tab for navigate
                pass

            page.goto(url, wait_until="domcontentloaded", timeout=20000)
            self._wait_settle(page, pause_sec=0.35)
            self._bring_to_front(page)
            site = friendly_site_name(page.url or url)
            snap = self._snapshot(page, prefix=f"Opened {site}.")
            snap["friendly"] = f"Opened {site}."
            return snap

        if action == "search_in_tab":
            query = str(p.get("query", "")).strip()
            site = str(p.get("site", "")).strip().lower()
            if not query:
                return {"message": "Specify a search query."}
            page = self._ensure_page()
            if site == "youtube":
                yt_tab = self._find_tab("youtube.com") or self._find_tab("youtube")
                if yt_tab is not None:
                    page = yt_tab
                    self._active_page = page
                if p.get("autoplay"):
                    video_url = resolve_youtube_top_video(query)
                    page.goto(video_url, wait_until="domcontentloaded", timeout=20000)
                    self._wait_settle(page, pause_sec=0.5)
                    self._bring_to_front(page)
                    return {"url": page.url, "title": page.title() or query, "friendly": f"Playing {query} on YouTube.", "message": f"Now playing {query} on YouTube."}
                if yt_tab is None:
                    page.goto("https://www.youtube.com", wait_until="domcontentloaded", timeout=20000)
                    self._wait_settle(page, pause_sec=0.4)
                self._bring_to_front(page)
                try:
                    box = page.locator('input[name="search_query"], ytd-searchbox input, input#search').first
                    box.click(timeout=3000)
                    box.fill(query)
                    box.press("Enter")
                except Exception:
                    page.goto(
                        f"https://www.youtube.com/results?search_query={urllib.parse.quote(query)}",
                        wait_until="domcontentloaded",
                        timeout=20000,
                    )
                self._wait_settle(page, pause_sec=0.7)
                snap = self._snapshot(page, prefix=f"Searched YouTube for {query}.")
                snap["friendly"] = f"Searched YouTube for {query}."
                return snap

            # General search inside active tab
            self._bring_to_front(page)
            page.goto(
                f"https://www.google.com/search?q={urllib.parse.quote(query)}",
                wait_until="domcontentloaded",
                timeout=20000,
            )
            self._wait_settle(page, pause_sec=0.4)
            snap = self._snapshot(page, prefix=f"Searched for {query}.")
            snap["friendly"] = f"Searched for {query}."
            return snap

        page = self._ensure_page()

        if action == "click":
            eid = p.get("element_id")
            text = str(p.get("text", "") or p.get("target", ""))
            loc = self._resolve_click_target(page, int(eid) if eid is not None else None, text)
            loc.scroll_into_view_if_needed(timeout=3000)
            prev_count = len(self._alive_pages())
            btn = str(p.get("button", "left"))
            if p.get("double_click"):
                loc.dblclick(button=btn, timeout=5000)
            else:
                loc.click(button=btn, timeout=5000)
            self._wait_settle(page, pause_sec=0.45)
            pages = self._alive_pages()
            if len(pages) > prev_count:
                self._active_page = pages[-1]
                page = self._active_page
            self._bring_to_front(page)
            return self._snapshot(page, prefix="Clicked element.")

        if action == "type":
            txt = str(p.get("text", ""))
            eid = p.get("element_id")
            target = str(p.get("target", ""))
            clear = bool(p.get("clear", True))
            submit = bool(p.get("submit", False))
            loc = self._resolve_input_target(page, int(eid) if eid is not None else None, target)
            loc.scroll_into_view_if_needed(timeout=3000)
            loc.click(timeout=4000)
            try:
                if clear:
                    loc.fill(txt, timeout=4000)
                else:
                    loc.press_sequentially(txt, delay=15)
            except Exception:
                if clear:
                    page.keyboard.press("Control+a")
                    page.keyboard.press("Backspace")
                page.keyboard.type(txt, delay=15)
            if submit:
                page.keyboard.press("Enter")
                self._wait_settle(page, pause_sec=0.55)
            else:
                self._wait_settle(page, pause_sec=0.2)
            self._bring_to_front(page)
            return self._snapshot(page, prefix=f"Typed into field{' and submitted' if submit else ''}.")

        if action == "press_key":
            combo = _normalize_key_combo(str(p.get("key", "Enter")))
            repeat = max(1, min(10, int(p.get("repeat", 1))))
            self._bring_to_front(page)
            for _ in range(repeat):
                page.keyboard.press(combo)
            self._wait_settle(page, pause_sec=0.3)
            return self._snapshot(page, prefix=f"Pressed {combo}.")

        if action == "scroll":
            direction = str(p.get("direction", "down")).lower().strip()
            amount = int(p.get("amount", 650))
            if direction == "top":
                page.evaluate("window.scrollTo({top: 0, behavior: 'instant'})")
            elif direction == "bottom":
                page.evaluate("window.scrollTo({top: document.documentElement.scrollHeight, behavior: 'instant'})")
            elif direction in {"up", "page_up"}:
                page.evaluate(f"window.scrollBy(0, -Math.abs({amount}))")
            else:
                page.evaluate(f"window.scrollBy(0, Math.abs({amount}))")
            time.sleep(0.25)
            return self._snapshot(page, prefix=f"Scrolled {direction}.")

        if action == "back":
            page.go_back(wait_until="domcontentloaded", timeout=15000)
            self._wait_settle(page, pause_sec=0.3)
            return self._snapshot(page, prefix="Navigated back.")

        if action == "forward":
            page.go_forward(wait_until="domcontentloaded", timeout=15000)
            self._wait_settle(page, pause_sec=0.3)
            return self._snapshot(page, prefix="Navigated forward.")

        if action in {"reload", "refresh"}:
            page.reload(wait_until="domcontentloaded", timeout=20000)
            self._wait_settle(page, pause_sec=0.35)
            return self._snapshot(page, prefix="Reloaded page.")

        if action == "select_option":
            eid = p.get("element_id")
            val = str(p.get("value", ""))
            loc = self._resolve_click_target(page, int(eid) if eid is not None else None, "")
            try:
                loc.select_option(label=val)
            except Exception:
                loc.select_option(value=val)
            self._wait_settle(page, pause_sec=0.3)
            return self._snapshot(page, prefix=f"Selected option '{val}'.")

        if action == "hover":
            eid = p.get("element_id")
            text = str(p.get("text", ""))
            loc = self._resolve_click_target(page, int(eid) if eid is not None else None, text)
            loc.hover(timeout=4000)
            time.sleep(0.25)
            return self._snapshot(page, prefix="Hovered element.")

        if action == "list_tabs":
            return self._snapshot(page, prefix="Current browser tabs:")

        if action == "switch_tab":
            pages = self._alive_pages()
            if not pages:
                return {"message": "No browser tabs are open."}
            target_pg = None
            if p.get("tab_index") is not None:
                idx = int(p["tab_index"])
                if 0 <= idx < len(pages):
                    target_pg = pages[idx]
            elif p.get("query"):
                target_pg = self._find_tab(str(p["query"]))
            else:
                cur_idx = pages.index(page) if page in pages else 0
                target_pg = pages[(cur_idx + 1) % len(pages)]
            if target_pg is None:
                return {"message": "No matching browser tab found."}
            self._active_page = target_pg
            self._bring_to_front(target_pg)
            return self._snapshot(target_pg, prefix="Switched tab.")

        if action == "close_tab":
            pages = self._alive_pages()
            if not pages:
                return {"message": "No browser tabs are open."}
            victim = None
            q = str(p.get("query", "")).strip()
            if p.get("tab_index") is not None:
                idx = int(p["tab_index"])
                if 0 <= idx < len(pages):
                    victim = pages[idx]
            elif q:
                victim = self._find_tab(q)
                if victim is None:
                    return {"message": f"No open '{q}' tab found in browser."}
            else:
                victim = page
            v_title = (victim.title() or "").split(" - ")[0][:40] if victim else "tab"
            victim.close()
            rem = self._alive_pages()
            if rem:
                self._active_page = rem[-1]
                self._bring_to_front(self._active_page)
                return self._snapshot(self._active_page, prefix=f"Closed {v_title or 'tab'}.")
            self._active_page = None
            return {"message": f"Closed {v_title or 'last'} tab.", "tabs": [], "elements": []}

        if action == "wait":
            secs = max(0.2, min(8.0, float(p.get("seconds", 1.5))))
            time.sleep(secs)
            return self._snapshot(page, prefix=f"Waited {secs:.1f}s.")

        raise ValueError(f"Unsupported browser action: {action}")

    def _teardown_on_worker(self) -> None:
        try:
            if self._context and not self._attached_cdp:
                self._context.close()
        except Exception:
            pass
        try:
            if self._pw:
                self._pw.stop()
        except Exception:
            pass
        self._active_page = None
        self._context = None
        self._browser = None
        self._pw = None
