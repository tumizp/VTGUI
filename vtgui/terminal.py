"""Minimal VT screen model shared by the engine transcript and the Tk terminal view."""
from __future__ import annotations

import unicodedata

DEFAULT_FG = -1
DEFAULT_BG = -1
FLAG_BOLD = 1
FLAG_DIM = 2
FLAG_ITALIC = 4
FLAG_UNDERLINE = 8
FLAG_REVERSE = 16
DEFAULT_STYLE = (DEFAULT_FG, DEFAULT_BG, 0)

PALETTE = (
    (0, 0, 0), (205, 49, 49), (13, 188, 121), (229, 229, 16),
    (36, 114, 200), (188, 63, 188), (17, 168, 205), (229, 229, 229),
    (102, 102, 102), (241, 76, 76), (35, 209, 139), (245, 245, 67),
    (59, 142, 234), (214, 112, 214), (41, 184, 219), (255, 255, 255),
)
CUBE = (0, 95, 135, 175, 215, 255)


def color_hex(code: int, default: str) -> str:
    if code == DEFAULT_FG or code < 0:
        return default
    if code & 0x1000000:
        return f"#{code & 0xFFFFFF:06x}"
    if 0 <= code < 16:
        r, g, b = PALETTE[code]
    elif 16 <= code < 232:
        index = code - 16
        r, g, b = CUBE[index // 36], CUBE[(index // 6) % 6], CUBE[index % 6]
    elif 232 <= code < 256:
        level = 8 + (code - 232) * 10
        r = g = b = min(255, level)
    else:
        return default
    return f"#{r:02x}{g:02x}{b:02x}"


def char_width(ch: str) -> int:
    if not ch:
        return 0
    cat = unicodedata.category(ch)
    if cat in ("Mn", "Me", "Cf") or unicodedata.combining(ch):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


def line_runs(cells) -> list[tuple[str, tuple]]:
    runs: list[tuple[str, tuple]] = []
    text = []
    style = None
    for ch, cell_style in cells:
        if ch == "":
            continue
        if cell_style != style:
            if text:
                runs.append(("".join(text), style))
            text = [ch]
            style = cell_style
        else:
            text.append(ch)
    if text:
        runs.append(("".join(text), style))
    return runs


def line_text(cells) -> str:
    return "".join(ch for ch, _ in cells if ch != "").rstrip()


class _Parser:
    def __init__(self, screen):
        self.screen = screen
        self.state = "normal"
        self.csi = ""
        self.osc = ""
        self.string_esc = False

    def feed(self, text: str):
        for ch in text:
            self._char(ch)

    def _char(self, ch: str):
        state = self.state
        if state == "normal":
            if ch == "\x1b":
                self.state = "escape"
            elif ch == "\r":
                self.screen.carriage_return()
            elif ch == "\n":
                self.screen.line_feed()
            elif ch == "\b":
                self.screen.backspace()
            elif ch == "\t":
                self.screen.tab()
            elif ch == "\x07" or ch == "\x00" or ch == "\x0e" or ch == "\x0f" or ch == "\x7f":
                return
            elif ch < " ":
                return
            else:
                self.screen.print_char(ch)
        elif state == "escape":
            if ch == "[":
                self.state = "csi"
                self.csi = ""
            elif ch == "]":
                self.state = "osc"
                self.osc = ""
            elif ch in ("P", "X", "^", "_"):
                self.state = "string"
                self.string_esc = False
            elif ch in ("(", ")", "*", "+"):
                self.state = "charset"
            elif ch == "7":
                self.screen.save_cursor()
                self.state = "normal"
            elif ch == "8":
                self.screen.restore_cursor()
                self.state = "normal"
            elif ch == "D":
                self.screen.line_feed()
                self.state = "normal"
            elif ch == "E":
                self.screen.carriage_return()
                self.screen.line_feed()
                self.state = "normal"
            elif ch == "M":
                self.screen.reverse_index()
                self.state = "normal"
            elif ch == "c":
                self.screen.reset()
                self.state = "normal"
            elif ch == "\x1b":
                self.state = "escape"
            else:
                self.state = "normal"
        elif state == "charset":
            self.state = "normal"
        elif state == "osc":
            if ch == "\x07":
                self.state = "normal"
            elif ch == "\x1b":
                self.state = "osc_esc"
        elif state == "osc_esc":
            self.state = "normal" if ch == "\\" else "osc"
        elif state == "string":
            if self.string_esc and ch == "\\":
                self.state = "normal"
            else:
                self.string_esc = ch == "\x1b"
        elif state == "csi":
            if ch == "\x1b":
                self.state = "escape"
                return
            if "\x40" <= ch <= "\x7e":
                self.screen.csi(self.csi, ch)
                self.state = "normal"
                self.csi = ""
            elif ch < " ":
                if ch == "\r":
                    self.screen.carriage_return()
                elif ch == "\n":
                    self.screen.line_feed()
                elif ch == "\b":
                    self.screen.backspace()
            elif len(self.csi) < 128:
                self.csi += ch


class TerminalScreen:
    """In-memory VT screen with scrollback callbacks.

    on_line(cells, wraps_next) is called for every line that scrolls off the top.
    """

    def __init__(self, cols: int = 120, rows: int = 30, on_line=None):
        self.cols = max(20, int(cols))
        self.rows_count = max(4, int(rows))
        self.on_line = on_line
        self.parser = _Parser(self)
        self.rows: list[list[tuple[str, tuple]]] = []
        self.wrap_next: list[bool] = []
        self.alt_rows = None
        self.alt_wrap = None
        self.alt_screen = False
        self.cx = 0
        self.cy = 0
        self.saved = (0, 0)
        self.style = DEFAULT_STYLE
        self.wrap_pending = False
        self.autowrap = True
        self.scroll_top = 0
        self.scroll_bottom = self.rows_count - 1
        self._blank()

    # ------------------------------------------------------------------ basics
    def _blank_row(self):
        return [(" ", DEFAULT_STYLE) for _ in range(self.cols)]

    def _blank(self):
        self.rows = [self._blank_row() for _ in range(self.rows_count)]
        self.wrap_next = [False] * self.rows_count

    def reset(self):
        self._blank()
        self.cx = self.cy = 0
        self.saved = (0, 0)
        self.style = DEFAULT_STYLE
        self.wrap_pending = False
        self.autowrap = True
        self.scroll_top = 0
        self.scroll_bottom = self.rows_count - 1
        self.alt_screen = False

    def resize(self, cols: int, rows: int):
        cols, rows = max(20, int(cols)), max(4, int(rows))
        if cols == self.cols and rows == self.rows_count:
            return
        old_rows, old_flags = self.rows, self.wrap_next
        old_cols = self.cols
        top_rows = max(0, len(old_rows) - rows)
        for index in range(top_rows):
            if self.on_line and not self.alt_screen:
                line = old_rows[index][:old_cols]
                self.on_line(line, old_flags[index])
        kept_rows = old_rows[top_rows:]
        kept_flags = old_flags[top_rows:]
        self.cols, self.rows_count = cols, rows
        blank = self._blank_row()
        new_rows, new_flags = [], []
        for offset in range(rows - len(kept_rows)):
            new_rows.append(list(blank))
            new_flags.append(False)
        for row, flag in zip(kept_rows, kept_flags):
            if cols >= old_cols:
                row = list(row) + [(" ", DEFAULT_STYLE)] * (cols - old_cols)
            else:
                row = list(row[:cols])
            new_rows.append(row)
            new_flags.append(flag)
        self.rows, self.wrap_next = new_rows, new_flags
        self.cx = min(self.cx, cols - 1)
        self.cy = min(self.cy, rows - 1)
        self.scroll_top, self.scroll_bottom = 0, rows - 1
        if self.alt_screen and self.alt_rows is not None:
            self.alt_rows = [self._blank_row() for _ in range(rows)]
            self.alt_wrap = [False] * rows

    def export_state(self) -> dict:
        return {
            "cols": self.cols,
            "rows": self.rows_count,
            "cells": [[cell for cell in row] for row in self.rows],
            "wrap_next": list(self.wrap_next),
            "cx": self.cx,
            "cy": self.cy,
            "saved": self.saved,
            "style": self.style,
            "wrap_pending": self.wrap_pending,
            "autowrap": self.autowrap,
            "scroll_top": self.scroll_top,
            "scroll_bottom": self.scroll_bottom,
            "alt_screen": self.alt_screen,
        }

    def load_state(self, state: dict):
        self.cols = state["cols"]
        self.rows_count = state["rows"]
        self.rows = [[tuple(cell) for cell in row] for row in state["cells"]]
        self.wrap_next = list(state["wrap_next"])
        self.cx = state["cx"]
        self.cy = state["cy"]
        self.saved = state["saved"]
        self.style = state["style"]
        self.wrap_pending = state["wrap_pending"]
        self.autowrap = state["autowrap"]
        self.scroll_top = state["scroll_top"]
        self.scroll_bottom = state["scroll_bottom"]
        self.alt_screen = state.get("alt_screen", False)

    def feed(self, text: str):
        self.parser.feed(text)

    def screen_lines(self):
        return [(list(row), self.wrap_next[i]) for i, row in enumerate(self.rows)]

    # ------------------------------------------------------------------ cursor
    def save_cursor(self):
        self.saved = (self.cx, self.cy)

    def restore_cursor(self):
        self.cx, self.cy = self.saved
        self.cx = min(self.cx, self.cols - 1)
        self.cy = min(self.cy, self.rows_count - 1)
        self.wrap_pending = False

    def carriage_return(self):
        self.cx = 0
        self.wrap_pending = False

    def backspace(self):
        self.wrap_pending = False
        if self.cx > 0:
            self.cx -= 1

    def tab(self):
        self.wrap_pending = False
        self.cx = min(self.cols - 1, (self.cx // 8 + 1) * 8)

    def _scroll_up(self, count: int = 1, top: int | None = None, bottom: int | None = None):
        top = self.scroll_top if top is None else top
        bottom = self.scroll_bottom if bottom is None else bottom
        for _ in range(max(1, count)):
            if top == 0 and bottom == self.rows_count - 1:
                cells = self.rows.pop(0)
                flag = self.wrap_next.pop(0)
                if self.on_line and not self.alt_screen:
                    self.on_line(cells, flag)
                self.rows.append(self._blank_row())
                self.wrap_next.append(False)
            else:
                self.rows.pop(top)
                self.wrap_next.pop(top)
                self.rows.insert(bottom, self._blank_row())
                self.wrap_next.insert(bottom, False)

    def _scroll_down(self, count: int = 1, top: int | None = None, bottom: int | None = None):
        top = self.scroll_top if top is None else top
        bottom = self.scroll_bottom if bottom is None else bottom
        for _ in range(max(1, count)):
            self.rows.pop(bottom)
            self.wrap_next.pop(bottom)
            self.rows.insert(top, self._blank_row())
            self.wrap_next.insert(top, False)

    def line_feed(self):
        self.wrap_pending = False
        if self.cy == self.scroll_bottom:
            self._scroll_up(1, self.scroll_top, self.scroll_bottom)
        elif self.cy < self.rows_count - 1:
            self.cy += 1

    def reverse_index(self):
        self.wrap_pending = False
        if self.cy == self.scroll_top:
            self._scroll_down(1, self.scroll_top, self.scroll_bottom)
        elif self.cy > 0:
            self.cy -= 1

    # ------------------------------------------------------------------ output
    def _wrap_line(self):
        self.wrap_next[self.cy] = True
        self.wrap_pending = False
        self.cx = 0
        if self.cy == self.scroll_bottom:
            self._scroll_up(1, self.scroll_top, self.scroll_bottom)
        elif self.cy < self.rows_count - 1:
            self.cy += 1

    def print_char(self, ch: str):
        width = char_width(ch)
        if width == 0:
            row = self.rows[self.cy]
            col = self.cx - 1
            while col >= 0 and row[col][0] == "":
                col -= 1
            if col >= 0:
                old, style = row[col]
                row[col] = (old + ch, style)
            return
        if self.wrap_pending:
            if self.autowrap:
                self._wrap_line()
            else:
                self.cx = self.cols - 1
                self.wrap_pending = False
        if width == 2 and self.cx >= self.cols - 1:
            if self.autowrap:
                self._wrap_line()
                if self.cx >= self.cols - 1:
                    self.cx = self.cols - 2
            else:
                width = 1
        row = self.rows[self.cy]
        row[self.cx] = (ch, self.style)
        if width == 2 and self.cx + 1 < self.cols:
            row[self.cx + 1] = ("", self.style)
        self.cx += width
        if self.cx >= self.cols:
            self.cx = self.cols - 1
            self.wrap_pending = True

    def _erase_range(self, row_index: int, start: int, end: int):
        row = self.rows[row_index]
        blank = (" ", DEFAULT_STYLE)
        for col in range(max(0, start), min(self.cols, end)):
            row[col] = blank

    # ------------------------------------------------------------------ CSI
    @staticmethod
    def _params(raw: str):
        raw = raw.replace(":", ";")
        values = []
        for part in raw.split(";"):
            try:
                values.append(int(part) if part else 0)
            except ValueError:
                values.append(0)
        return values

    def csi(self, raw: str, final: str):
        private = ""
        if raw and raw[0] in "?>=!<":
            private = raw[0]
            raw = raw[1:]
        params = self._params(raw)

        def arg(index: int, default: int = 1) -> int:
            value = params[index] if index < len(params) else 0
            return value if value else default

        self.wrap_pending = False
        if final in ("H", "f") and not private:
            row = arg(0) - 1
            col = arg(1) - 1
            self.cy = max(0, min(self.rows_count - 1, row))
            self.cx = max(0, min(self.cols - 1, col))
        elif final == "A" and not private:
            self.cy = max(self.scroll_top if self.cy >= self.scroll_top else 0, self.cy - arg(0))
        elif final == "B" and not private:
            limit = self.scroll_bottom if self.cy <= self.scroll_bottom else self.rows_count - 1
            self.cy = min(limit, self.cy + arg(0))
        elif final == "C" and not private:
            self.cx = min(self.cols - 1, self.cx + arg(0))
        elif final == "D" and not private:
            self.cx = max(0, self.cx - arg(0))
        elif final == "E" and not private:
            self.cy = min(self.rows_count - 1, self.cy + arg(0))
            self.cx = 0
        elif final == "F" and not private:
            self.cy = max(0, self.cy - arg(0))
            self.cx = 0
        elif final == "G" and not private:
            self.cx = max(0, min(self.cols - 1, arg(0) - 1))
        elif final == "d" and not private:
            self.cy = max(0, min(self.rows_count - 1, arg(0) - 1))
        elif final in ("J", "K") and not private:
            mode = params[0] if params else 0
            if final == "J":
                if mode in (2, 3):
                    self._blank()
                    self.wrap_next = [False] * self.rows_count
                elif mode == 0:
                    self._erase_range(self.cy, self.cx, self.cols)
                    self.wrap_next[self.cy] = False
                    for row in range(self.cy + 1, self.rows_count):
                        self._erase_range(row, 0, self.cols)
                        self.wrap_next[row] = False
                elif mode == 1:
                    for row in range(0, self.cy):
                        self._erase_range(row, 0, self.cols)
                        self.wrap_next[row] = False
                    self._erase_range(self.cy, 0, self.cx + 1)
            else:
                if mode == 2:
                    self._erase_range(self.cy, 0, self.cols)
                    self.wrap_next[self.cy] = False
                elif mode == 0:
                    self._erase_range(self.cy, self.cx, self.cols)
                elif mode == 1:
                    self._erase_range(self.cy, 0, self.cx + 1)
        elif final == "L" and not private:
            count = min(arg(0), self.scroll_bottom - self.cy + 1)
            if self.scroll_top <= self.cy <= self.scroll_bottom:
                for _ in range(count):
                    self.rows.pop(self.scroll_bottom)
                    self.wrap_next.pop(self.scroll_bottom)
                    self.rows.insert(self.cy, self._blank_row())
                    self.wrap_next.insert(self.cy, False)
        elif final == "M" and not private:
            count = min(arg(0), self.scroll_bottom - self.cy + 1)
            if self.scroll_top <= self.cy <= self.scroll_bottom:
                for _ in range(count):
                    self.rows.pop(self.cy)
                    self.wrap_next.pop(self.cy)
                    self.rows.insert(self.scroll_bottom, self._blank_row())
                    self.wrap_next.insert(self.scroll_bottom, False)
        elif final == "P" and not private:
            count = min(arg(0), self.cols - self.cx)
            row = self.rows[self.cy]
            del row[self.cx:self.cx + count]
            row.extend([(" ", DEFAULT_STYLE)] * count)
        elif final == "@" and not private:
            count = min(arg(0), self.cols - self.cx)
            row = self.rows[self.cy]
            for _ in range(count):
                row.insert(self.cx, (" ", DEFAULT_STYLE))
            del row[self.cols:]
        elif final == "X" and not private:
            self._erase_range(self.cy, self.cx, self.cx + arg(0))
        elif final == "S" and not private:
            self._scroll_up(arg(0))
        elif final == "T" and not private:
            self._scroll_down(arg(0))
        elif final == "m" and not private:
            self._sgr(params)
        elif final == "r" and not private:
            top = arg(0) - 1
            bottom = arg(1, self.rows_count) - 1
            if 0 <= top < bottom < self.rows_count:
                self.scroll_top, self.scroll_bottom = top, bottom
            else:
                self.scroll_top, self.scroll_bottom = 0, self.rows_count - 1
            self.cx = self.cy = 0
        elif final == "s" and not private:
            self.save_cursor()
        elif final == "u" and not private:
            self.restore_cursor()
        elif final in ("h", "l") and private == "?":
            mode = params[0] if params else 0
            on = final == "h"
            if mode == 7:
                self.autowrap = on
            elif mode in (1049, 1047, 47):
                self._set_alt_screen(on)
                if mode == 1049 and on:
                    self.save_cursor()

    def _set_alt_screen(self, enable: bool):
        if enable and not self.alt_screen:
            self.alt_rows, self.alt_wrap = self.rows, self.wrap_next
            self.rows = [self._blank_row() for _ in range(self.rows_count)]
            self.wrap_next = [False] * self.rows_count
            self.cx = self.cy = 0
            self.alt_screen = True
        elif not enable and self.alt_screen:
            if self.alt_rows is not None:
                self.rows, self.wrap_next = self.alt_rows, self.alt_wrap
            self.alt_rows = self.alt_wrap = None
            self.alt_screen = False
            self.cx = self.cy = 0

    def _sgr(self, params):
        fg, bg, flags = self.style
        if not params:
            params = [0]
        index = 0
        while index < len(params):
            code = params[index]
            if code == 0:
                fg, bg, flags = DEFAULT_FG, DEFAULT_BG, 0
            elif code == 1:
                flags |= FLAG_BOLD
            elif code == 2:
                flags |= FLAG_DIM
            elif code == 3:
                flags |= FLAG_ITALIC
            elif code == 4:
                flags |= FLAG_UNDERLINE
            elif code == 7:
                flags |= FLAG_REVERSE
            elif code == 22:
                flags &= ~(FLAG_BOLD | FLAG_DIM)
            elif code == 23:
                flags &= ~FLAG_ITALIC
            elif code == 24:
                flags &= ~FLAG_UNDERLINE
            elif code == 27:
                flags &= ~FLAG_REVERSE
            elif 30 <= code <= 37:
                fg = code - 30
            elif code == 39:
                fg = DEFAULT_FG
            elif 40 <= code <= 47:
                bg = code - 40
            elif code == 49:
                bg = DEFAULT_BG
            elif 90 <= code <= 97:
                fg = code - 90 + 8
            elif 100 <= code <= 107:
                bg = code - 100 + 8
            elif code in (38, 48):
                target = "fg" if code == 38 else "bg"
                if index + 1 < len(params) and params[index + 1] == 5 and index + 2 < len(params):
                    value = params[index + 2] & 0xFF
                    if target == "fg":
                        fg = value
                    else:
                        bg = value
                    index += 2
                elif index + 1 < len(params) and params[index + 1] == 2 and index + 4 < len(params):
                    start = index + 2
                    r, g, b = params[start] & 0xFF, params[start + 1] & 0xFF, params[start + 2] & 0xFF
                    value = 0x1000000 | (r << 16) | (g << 8) | b
                    if target == "fg":
                        fg = value
                    else:
                        bg = value
                    index += 4
            index += 1
        self.style = (fg, bg, flags)
