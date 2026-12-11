"""Terminal client for choosing data sources: `nectre-gate select`.

A scrollable checklist of every bundled source, grouped by category, with each source's terms beside it. Turning on
a source with restricted terms opens a screen listing those restrictions; it is enabled only if the user presses `y`.
Nothing changes until the user saves and confirms.

Key handling (`SelectorApp.handle_key`) is separate from drawing so it can be tested without a terminal.
"""

from __future__ import annotations

import textwrap
from dataclasses import dataclass, field

from .selection import LEVEL_LABEL, Entry, NeedsAcceptance, Selection, describe_terms

HELP = [
    "up/down or j/k   move              space   turn a source on/off",
    "PgUp/PgDn        page              o       turn on every OPEN source in this category",
    "tab / shift-tab  next/prev group   x       turn off every source in this category",
    "/                filter by text    1/2/3   show only OPEN / COND / RESTRICTED (0 = all)",
    "e                enabled only      s       review and save        q   quit       ?  help",
]


@dataclass
class Modal:
    kind: str  # accept | confirm_save | confirm_quit | help | message
    lines: list[str]
    entry: Entry | None = None


@dataclass
class SelectorApp:
    selection: Selection
    cursor: int = 0
    top: int = 0
    text_filter: str = ""
    level_filter: str | None = None
    enabled_only: bool = False
    typing_filter: bool = False
    modal: Modal | None = None
    done: bool = False
    saved: tuple[list[Entry], list[Entry]] | None = None
    status: str = ""
    accepted_now: list[str] = field(default_factory=list)

    # --- view model --------------------------------------------------------------------------------------------------
    def rows(self) -> list[Entry]:
        return self.selection.filter(level=self.level_filter, text=self.text_filter,
                                     enabled=True if self.enabled_only else None)

    def current(self) -> Entry | None:
        rows = self.rows()
        if not rows:
            return None
        self.cursor = max(0, min(self.cursor, len(rows) - 1))
        return rows[self.cursor]

    def counts(self) -> dict[str, int]:
        sel = [e for e in self.selection.entries if e.selected]
        to_enable, to_disable = self.selection.pending()
        return {"selected": len(sel), "endpoints": sum(len(e.source.endpoints) for e in sel),
                "restricted": sum(e.level == "restricted" for e in sel), "add": len(to_enable), "remove": len(to_disable)}

    # --- input -------------------------------------------------------------------------------------------------------
    def handle_key(self, key: str) -> None:
        """Keys are strings: single characters, or 'UP', 'DOWN', 'PGUP', 'PGDN', 'TAB', 'BTAB', 'ENTER', 'ESC', 'BACKSPACE'."""
        self.status = ""
        if self.modal:
            return self._modal_key(key)
        if self.typing_filter:
            return self._filter_key(key)
        rows = self.rows()
        n = len(rows)
        if key in ("DOWN", "j"):
            self.cursor = min(self.cursor + 1, max(n - 1, 0))
        elif key in ("UP", "k"):
            self.cursor = max(self.cursor - 1, 0)
        elif key == "PGDN":
            self.cursor = min(self.cursor + 10, max(n - 1, 0))
        elif key == "PGUP":
            self.cursor = max(self.cursor - 10, 0)
        elif key in ("TAB", "BTAB"):
            self._jump_category(rows, 1 if key == "TAB" else -1)
        elif key == " ":
            self._toggle(self.current())
        elif key == "o":
            cur = self.current()
            if cur:
                group = [e for e in rows if e.category == cur.category and e.level == "open"]
                self.selection.select_many(group)
                self.status = f"turned on {len(group)} OPEN sources in {cur.category}"
        elif key == "x":
            cur = self.current()
            if cur:
                for e in rows:
                    if e.category == cur.category:
                        self.selection.deselect(e.id)
                self.status = f"turned off every source in {cur.category}"
        elif key == "/":
            self.typing_filter = True
        elif key in ("0", "1", "2", "3"):
            self.level_filter = {"0": None, "1": "open", "2": "conditions", "3": "restricted"}[key]
            self.cursor = 0
        elif key == "e":
            self.enabled_only = not self.enabled_only
            self.cursor = 0
        elif key == "?":
            self.modal = Modal("help", HELP)
        elif key == "s":
            if any(self.selection.pending()):
                self.modal = Modal("confirm_save", self._save_summary())
            else:
                self.modal = Modal("message", ["No changes to save.", "", "Press any key."])
        elif key in ("q", "ESC"):
            if any(self.selection.pending()):
                self.modal = Modal("confirm_quit", ["You have unsaved changes.", "", "Quit without saving? (y/n)"])
            else:
                self.done = True

    def _toggle(self, e: Entry | None) -> None:
        if e is None:
            return
        if e.custom:
            self.status = f"{e.id} was added by hand; manage it with `nectre-gate remove {e.id}`"
            return
        try:
            self.selection.toggle(e.id)
            self.status = f"{e.id} {'on' if e.selected else 'off'}"
        except NeedsAcceptance:
            s = e.source
            lines = [f"{s.name} ({s.id}) has RESTRICTED terms.", "",
                     "By turning it on you confirm that your use will respect:", ""]
            lines += [f"  * {r}" for r in s.terms.restrictions]
            lines += ["", *[ln for ln in describe_terms(s) if not ln.startswith(("Terms:", "Restriction:"))], "",
                      "Press y to accept these terms and turn it on, any other key to cancel."]
            self.modal = Modal("accept", lines, e)

    def _modal_key(self, key: str) -> None:
        m, self.modal = self.modal, None
        if m.kind == "accept":
            if key in ("y", "Y"):
                self.selection.select(m.entry.id, accept_terms=True)
                self.accepted_now.append(m.entry.id)
                self.status = f"accepted terms; {m.entry.id} on"
            else:
                self.status = f"{m.entry.id} left off"
        elif m.kind == "confirm_save":
            if key in ("y", "Y"):
                self.saved = self.selection.apply()
                self.done = True
        elif m.kind == "confirm_quit":
            if key in ("y", "Y"):
                self.done = True

    def _filter_key(self, key: str) -> None:
        if key in ("ENTER", "ESC"):
            self.typing_filter = False
            if key == "ESC":
                self.text_filter = ""
        elif key == "BACKSPACE":
            self.text_filter = self.text_filter[:-1]
        elif len(key) == 1 and key.isprintable():
            self.text_filter += key
        self.cursor = 0

    def _jump_category(self, rows: list[Entry], step: int) -> None:
        if not rows:
            return
        cats = list(dict.fromkeys(e.category for e in rows))
        cur = rows[self.cursor].category
        nxt = cats[(cats.index(cur) + step) % len(cats)]
        self.cursor = next(i for i, e in enumerate(rows) if e.category == nxt)

    def _save_summary(self) -> list[str]:
        to_enable, to_disable = self.selection.pending()
        lines = [f"Enable {len(to_enable)} and disable {len(to_disable)} sources?", ""]
        if to_enable:
            lines.append("Turn on:")
            for e in to_enable:
                extra = "  [restricted: terms accepted]" if e.level == "restricted" else ""
                lines.append(f"  + {e.id:32} {LEVEL_LABEL[e.level]}{extra}")
        if to_disable:
            lines.append("Turn off:")
            lines += [f"  - {e.id}" for e in to_disable]
        attributions = [e for e in to_enable if e.source.terms.attribution]
        if attributions:
            lines += ["", "These ask for credit when you use their data:"]
            lines += [f"  {e.id}: {e.source.terms.attribution}" for e in attributions]
        lines += ["", "Press y to save, any other key to keep editing."]
        return lines


# --- curses front end ----------------------------------------------------------------------------------------------

_KEYMAP = {}


def _key_name(curses, ch: int) -> str:
    if not _KEYMAP:
        _KEYMAP.update({curses.KEY_UP: "UP", curses.KEY_DOWN: "DOWN", curses.KEY_PPAGE: "PGUP", curses.KEY_NPAGE: "PGDN",
                        curses.KEY_BTAB: "BTAB", curses.KEY_BACKSPACE: "BACKSPACE", curses.KEY_ENTER: "ENTER",
                        9: "TAB", 10: "ENTER", 13: "ENTER", 27: "ESC", 127: "BACKSPACE", 8: "BACKSPACE"})
    if ch in _KEYMAP:
        return _KEYMAP[ch]
    return chr(ch) if 0 <= ch < 0x110000 else ""


def _draw(curses, scr, app: SelectorApp, colors: dict[str, int]) -> None:
    scr.erase()
    h, w = scr.getmaxyx()
    if h < 16 or w < 70:
        scr.addstr(0, 0, "Make the terminal at least 70x16 (q to quit)."[: w - 1])
        scr.refresh()
        return
    c = app.counts()
    head = f" Nectre-gate · choose data sources   {c['selected']} on ({c['endpoints']} endpoints, {c['restricted']} restricted)"
    pend = f"   unsaved: +{c['add']} -{c['remove']}" if c["add"] or c["remove"] else ""
    scr.addstr(0, 0, (head + pend).ljust(w - 1)[: w - 1], curses.A_REVERSE)
    legend = " OPEN no restrictions   COND attribution/terms/quotas   RESTRICTED must accept terms   ? help"
    filt = []
    if app.level_filter:
        filt.append(f"level={app.level_filter}")
    if app.text_filter or app.typing_filter:
        filt.append(f"filter=/{app.text_filter}{'_' if app.typing_filter else ''}")
    if app.enabled_only:
        filt.append("enabled only")
    scr.addstr(1, 0, (legend + ("   [" + ", ".join(filt) + "]" if filt else ""))[: w - 1], curses.A_DIM)

    list_w = max(46, w * 11 // 20)
    list_h = h - 4
    rows = app.rows()
    cur = app.current()
    if app.cursor < app.top:
        app.top = app.cursor
    if app.cursor >= app.top + list_h:
        app.top = app.cursor - list_h + 1
    last_cat = rows[app.top - 1].category if app.top > 0 and rows else None
    y = 2
    for i in range(app.top, min(len(rows), app.top + list_h)):
        e = rows[i]
        if y >= 2 + list_h:
            break
        if e.category != last_cat:
            scr.addstr(y, 0, f" {e.category} ".ljust(list_w - 1, "─")[: list_w - 1], curses.A_BOLD)
            last_cat = e.category
            y += 1
            if y >= 2 + list_h:
                break
        box = "[x]" if e.selected else "[ ]"
        mark = "*" if e.selected != e.enabled else " "
        label = LEVEL_LABEL[e.level][:4] if e.level != "restricted" else "RSTR"
        text = f" {box}{mark}{label:4}  {e.id:28} {len(e.source.endpoints):2} ep"
        attr = curses.A_REVERSE if i == app.cursor else 0
        scr.addstr(y, 0, text.ljust(list_w - 1)[: list_w - 1], attr)
        scr.addstr(y, 5, f"{label:4}", (attr | colors.get(e.level, 0)))
        y += 1
    if not rows:
        scr.addstr(3, 1, "No sources match. Press 0 for all levels, / then ESC to clear the filter.")

    # details pane
    x = list_w + 1
    dw = w - x - 1
    if cur and dw > 20:
        s = cur.source
        lines = [s.name, f"{s.id} · {cur.category} · {len(s.endpoints)} endpoints"
                 + ("  (added by hand)" if cur.custom else ""), ""]
        lines += textwrap.wrap(s.description, dw) + [""]
        for ln in describe_terms(s):
            lines += textwrap.wrap(ln, dw, subsequent_indent="  ")
        lines += ["", "Endpoints: " + ", ".join(ep.id for ep in s.endpoints)]
        for j, ln in enumerate(lines[: list_h]):
            attr = curses.A_BOLD if j == 0 else 0
            if ln.startswith("Terms:"):
                attr = colors.get(cur.level, 0) | curses.A_BOLD
            if ln.startswith("Restriction:"):
                attr = colors.get("restricted", 0)
            scr.addstr(2 + j, x, ln[:dw], attr)

    foot = app.status or "space toggle · o all OPEN in group · / filter · 1/2/3 level · s save · q quit · ? help"
    scr.addstr(h - 1, 0, (" " + foot).ljust(w - 1)[: w - 1], curses.A_REVERSE)

    if app.modal:
        m = app.modal
        mw = min(w - 4, max(60, max(len(ln) for ln in m.lines) + 4))
        body = [seg for ln in m.lines for seg in (textwrap.wrap(ln, mw - 4, drop_whitespace=False) or [""])]
        mh = min(h - 2, len(body) + 2)
        win = curses.newwin(mh, mw, max(0, (h - mh) // 2), max(0, (w - mw) // 2))
        win.erase()
        win.box()
        for j, ln in enumerate(body[: mh - 2]):
            attr = colors.get("restricted", 0) if m.kind == "accept" and ln.strip().startswith("*") else 0
            win.addstr(1 + j, 2, ln[: mw - 4], attr)
        win.noutrefresh()
    scr.noutrefresh()
    curses.doupdate()


def run(selection: Selection) -> SelectorApp:
    import curses

    app = SelectorApp(selection)

    def main(scr):
        curses.curs_set(0)
        scr.keypad(True)
        colors = {}
        if curses.has_colors():
            curses.start_color()
            curses.use_default_colors()
            for i, (lvl, col) in enumerate((("open", curses.COLOR_GREEN), ("conditions", curses.COLOR_YELLOW),
                                            ("restricted", curses.COLOR_RED)), start=1):
                curses.init_pair(i, col, -1)
                colors[lvl] = curses.color_pair(i)
        while not app.done:
            _draw(curses, scr, app, colors)
            key = _key_name(curses, scr.getch())
            if key:
                app.handle_key(key)

    curses.wrapper(main)
    return app
