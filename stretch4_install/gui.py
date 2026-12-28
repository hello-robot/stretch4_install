"""
stretch_update GUI: a "Software Updater" style window for every Stretch 4 update.

Lists what each stretch_update_* updater found, with a button per item and Update All.
Updates that need sudo or prompts (ROS workspace, services, firmware) run their
command line tool in a terminal window; the rest run in the background.
"""

from __future__ import annotations

import os
import queue
import shlex
import shutil
import subprocess
import threading
import tkinter as tk
import tkinter.font as tkfont
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from tkinter import messagebox, ttk

from stretch4_install.updaters import all_updaters
from stretch4_install.updaters.base import (
    STATUS_ERROR,
    STATUS_MISSING,
    STATUS_OK,
    STATUS_UPDATE,
    CheckResult,
    UpdateItem,
    Updater,
)

C = {
    'bg':        '#f4f5f7',
    'card':      '#ffffff',
    'border':    '#e1e4e8',
    'text':      '#1f2328',
    'muted':     '#656d76',
    'accent':    '#e95420',   # Ubuntu orange
    'accent_hi': '#c7461a',
    'blue':      '#0969da',
    'blue_hi':   '#0550ae',
    'blue_bg':   '#ddf4ff',
    'green':     '#1a7f37',
    'green_bg':  '#dafbe1',
    'amber':     '#9a6700',
    'amber_bg':  '#fff8c5',
    'red':       '#cf222e',
    'red_hi':    '#a40e26',
    'red_bg':    '#ffebe9',
    'grey_bg':   '#eaeef2',
    'log_bg':    '#24292f',
    'log_fg':    '#d0d7de',
}

# Updater name -> (chip text, chip color)
CHIPS = {
    'python_packages': ('Py', '#3776ab'),
    'ros_workspace': ('ROS', '#22314e'),
    'services': ('svc', '#6e40c9'),
    'system': ('sys', '#1b7c83'),
    'firmware': ('fw', '#bf8700'),
}

# Status -> (pill text, fg, bg) for items without an action button. Info items get no
# pill: their detail line says what there is to know.
PILLS = {
    STATUS_OK: ('✓ Up to date', C['green'], C['green_bg']),
    STATUS_ERROR: ('Problem', C['red'], C['red_bg']),
}


def plural(n: int, word: str) -> str:
    """
    Format a count with a pluralized noun.

    Args:
        n: The count.
        word: The singular noun.

    Returns:
        E.g. '1 update' or '3 updates'.
    """
    return f'{n} {word}{"" if n == 1 else "s"}'


def terminal_command(cmd: list[str]) -> list[str] | None:
    """
    Wrap a command so it runs in a new terminal window and waits for it to close.

    Args:
        cmd: The command to run.

    Returns:
        The terminal invocation, or None if no supported terminal is installed.
    """
    script = (f'{shlex.join(cmd)}; status=$?; echo; '
              'read -p "Finished (exit status $status). Press Enter to close this window..."; exit $status')
    if shutil.which('gnome-terminal'):
        return ['gnome-terminal', '--wait', '--title', 'Stretch Update', '--', 'bash', '-c', script]
    if shutil.which('x-terminal-emulator'):
        return ['x-terminal-emulator', '-e', 'bash', '-c', script]
    if shutil.which('xterm'):
        return ['xterm', '-e', 'bash', '-c', script]
    return None


def main() -> int:
    """
    Open the stretch_update window.

    Returns:
        Process exit status: 1 if no window can be opened, else 0 when the window closes.
    """
    try:
        root = tk.Tk()
    except tk.TclError as e:
        print(f'Could not open a window ({e}). Use stretch_update --check or --auto_install instead.')
        return 1
    UpdaterApp(root)
    root.mainloop()
    return 0


class UpdaterApp:
    """The stretch_update window."""

    def __init__(self, root) -> None:
        """
        Build the window and start the first check.

        Args:
            root: The Tk root window.

        Returns:
            None.
        """
        self.root = root
        # Worker threads never touch Tk: they queue calls that the Tk thread runs
        self._calls: queue.Queue = queue.Queue()
        self.updaters: list[Updater] = all_updaters()
        self.results: dict[str, CheckResult] = {}
        self.busy = False
        # Pending update rows, for Update All: (updater, item, button, error label)
        self.pending: list[tuple[Updater, UpdateItem, FlatButton, object]] = []

        families = set(tkfont.families(root))
        fam = next((f for f in ('Ubuntu', 'Cantarell', 'Noto Sans', 'DejaVu Sans') if f in families), 'TkDefaultFont')
        self.f_title = (fam, 16, 'bold')
        self.f_sub = (fam, 10)
        self.f_name = (fam, 11, 'bold')
        self.f_body = (fam, 10)
        self.f_small = (fam, 9, 'bold')
        self.f_btn = (fam, 10, 'bold')

        root.title('Stretch Software Updater')
        root.geometry('820x760')
        root.minsize(640, 480)
        root.configure(bg=C['bg'])

        self._build_header()
        self._build_footer()
        self._build_details()
        self._build_content()
        self._drain_calls()
        self.check()

    def _call_soon(self, fn: Callable, *args) -> None:
        """
        Run a function on the Tk thread. Safe to call from any thread.

        Args:
            fn: The function to run.
            *args: Its arguments.

        Returns:
            None.
        """
        self._calls.put((fn, args))

    def _drain_calls(self) -> None:
        """
        Run the calls queued by worker threads, then poll again shortly.

        Returns:
            None.
        """
        while True:
            try:
                fn, args = self._calls.get_nowait()
            except queue.Empty:
                break
            fn(*args)
        self.root.after(50, self._drain_calls)

    # ---- layout ------------------------------------------------------------
    def _build_header(self) -> None:
        """
        Build the header: status icon, title, subtitle and Check Again.

        Returns:
            None.
        """
        header = tk.Frame(self.root, bg=C['card'], padx=20, pady=16)
        header.pack(fill='x')
        self.header = header
        tk.Frame(self.root, bg=C['border'], height=1).pack(fill='x')

        self.icon = tk.Canvas(header, width=52, height=52, bg=C['card'], highlightthickness=0)
        self.icon.pack(side='left')
        text = tk.Frame(header, bg=C['card'])
        text.pack(side='left', fill='x', expand=True, padx=14)
        self.title = tk.Label(text, font=self.f_title, bg=C['card'], fg=C['text'], anchor='w')
        self.title.pack(fill='x')
        self.subtitle = tk.Label(text, font=self.f_sub, bg=C['card'], fg=C['muted'], anchor='w')
        self.subtitle.pack(fill='x')

        self.check_btn = FlatButton(header, 'Check Again', self.check, bg=C['bg'], fg=C['text'],
                                    hover=C['border'], font=self.f_btn)
        self.check_btn.pack(side='right')

        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('Thin.Horizontal.TProgressbar', thickness=3, background=C['accent'],
                        troughcolor=C['card'], bordercolor=C['card'], lightcolor=C['accent'], darkcolor=C['accent'])
        self.progress = ttk.Progressbar(self.root, mode='indeterminate', style='Thin.Horizontal.TProgressbar')

    def _build_content(self) -> None:
        """
        Build the scrollable area that holds the update lists.

        Returns:
            None.
        """
        wrap = tk.Frame(self.root, bg=C['bg'])
        wrap.pack(fill='both', expand=True)
        self.canvas = tk.Canvas(wrap, bg=C['bg'], highlightthickness=0)
        sb = ttk.Scrollbar(wrap, orient='vertical', command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=sb.set)
        sb.pack(side='right', fill='y')
        self.canvas.pack(side='left', fill='both', expand=True)
        self.content = tk.Frame(self.canvas, bg=C['bg'], padx=20, pady=12)
        win = self.canvas.create_window(0, 0, window=self.content, anchor='nw')
        self.content.bind('<Configure>', lambda e: self.canvas.configure(scrollregion=self.canvas.bbox('all')))
        self.canvas.bind('<Configure>', lambda e: self.canvas.itemconfigure(win, width=e.width))
        for seq, d in (('<Button-4>', -1), ('<Button-5>', 1)):
            self.root.bind_all(seq, lambda e, d=d: self.canvas.yview_scroll(d, 'units'))
        self.root.bind_all('<MouseWheel>', lambda e: self.canvas.yview_scroll(-1 if e.delta > 0 else 1, 'units'))

    def _build_details(self) -> None:
        """
        Build the collapsible log of command output.

        Returns:
            None.
        """
        self.details_open = False
        bar = tk.Frame(self.root, bg=C['bg'], padx=20)
        bar.pack(side='bottom', fill='x')
        self.details_toggle = tk.Label(bar, text='▸ Show details', font=self.f_body, bg=C['bg'],
                                       fg=C['blue'], cursor='hand2')
        self.details_toggle.pack(anchor='w', pady=(4, 4))
        self.details_toggle.bind('<Button-1>', lambda e: self._toggle_details())
        self.log_text = tk.Text(bar, height=8, state='disabled', wrap='word', bg=C['log_bg'], fg=C['log_fg'],
                                font=('DejaVu Sans Mono', 9), relief='flat', padx=10, pady=8)

    def _build_footer(self) -> None:
        """
        Build the footer with Close and Update All.

        Returns:
            None.
        """
        tk.Frame(self.root, bg=C['border'], height=1).pack(side='bottom', fill='x')
        footer = tk.Frame(self.root, bg=C['card'], padx=20, pady=12)
        footer.pack(side='bottom', fill='x')
        FlatButton(footer, 'Close', self.root.destroy, bg=C['bg'], fg=C['text'],
                   hover=C['border'], font=self.f_btn).pack(side='right')
        self.update_all_btn = FlatButton(footer, 'Update All', self.update_all, bg=C['accent'],
                                         hover=C['accent_hi'], font=self.f_btn)
        self.update_all_btn.pack(side='right', padx=8)

    def _toggle_details(self) -> None:
        """
        Show or hide the log.

        Returns:
            None.
        """
        self.details_open = not self.details_open
        if self.details_open:
            self.log_text.pack(fill='x', pady=(0, 8))
            self.details_toggle.configure(text='▾ Hide details')
        else:
            self.log_text.pack_forget()
            self.details_toggle.configure(text='▸ Show details')

    # ---- state -------------------------------------------------------------
    def _set_header(self, state: str, title: str, subtitle: str = '') -> None:
        """
        Set the header's icon and text.

        Args:
            state: One of 'checking', 'updates', 'ok', 'working', 'problem'.
            title: The header title.
            subtitle: The line below the title.

        Returns:
            None.
        """
        color, symbol = {'checking': (C['blue'], '↻'), 'updates': (C['accent'], '↑'), 'ok': (C['green'], '✓'),
                         'working': (C['blue'], '↓'), 'problem': (C['red'], '!')}[state]
        self.icon.delete('all')
        self.icon.create_oval(2, 2, 50, 50, fill=color, outline='')
        self.icon.create_text(26, 26, text=symbol, fill='white', font=(self.f_title[0], 20, 'bold'))
        self.title.configure(text=title)
        self.subtitle.configure(text=subtitle)

    def _set_busy(self, busy: bool) -> None:
        """
        Show or hide the progress bar and enable or disable the buttons.

        Args:
            busy: Whether a check or update is running.

        Returns:
            None.
        """
        self.busy = busy
        self.check_btn.set(enabled=not busy, fg=C['muted'] if busy else C['text'])
        if busy:
            self.progress.pack(fill='x', after=self.header)
            self.progress.start(12)
        else:
            self.progress.stop()
            self.progress.pack_forget()
        self._refresh_update_all()

    def _refresh_update_all(self) -> None:
        """
        Update the Update All button's count and enabled state.

        Returns:
            None.
        """
        n = len(self.pending)
        enabled = n > 0 and not self.busy
        self.update_all_btn.set(text=f'Update All ({n})' if n else 'Update All',
                                bg=C['accent'] if enabled else C['border'], hover=C['accent_hi'] if enabled else None,
                                fg='white' if enabled else C['muted'], enabled=enabled)

    def log(self, msg: str) -> None:
        """
        Append a line to the log. Safe to call from any thread.

        Args:
            msg: The line to append.

        Returns:
            None.
        """
        def do() -> None:
            self.log_text.configure(state='normal')
            self.log_text.insert('end', msg.rstrip() + '\n')
            self.log_text.see('end')
            self.log_text.configure(state='disabled')
        self._call_soon(do)

    # ---- checking ----------------------------------------------------------
    def check(self) -> None:
        """
        Clear the lists and run every updater's check in the background.

        Returns:
            None.
        """
        for w in self.content.winfo_children():
            w.destroy()
        self.pending = []
        self._set_header('checking', 'Checking for updates…', 'Python packages, ROS workspace, services and firmware')
        self._set_busy(True)
        threading.Thread(target=self._check_worker, daemon=True).start()

    def _check_worker(self) -> None:
        """
        Run every check (in a thread), then show the results.

        Returns:
            None.
        """
        def run(updater: Updater) -> CheckResult:
            self.log(f'Checking {updater.title.lower()}...')
            try:
                return updater.check()
            except Exception as e:
                return CheckResult(warnings=[f'Check failed: {e}'], complete=False)

        # The checks are independent and mostly wait on the network, so run them together
        with ThreadPoolExecutor(max_workers=len(self.updaters)) as pool:
            results = dict(zip((u.name for u in self.updaters), pool.map(run, self.updaters)))
        for updater in self.updaters:
            for w in results[updater.name].warnings:
                self.log(f'{updater.title}: {w}')
        self.log('Check complete.\n')
        self._call_soon(self._show, results)

    def _show(self, results: dict[str, CheckResult]) -> None:
        """
        Render the check results.

        Args:
            results: Check result per updater name.

        Returns:
            None.
        """
        self.results = results
        n_problems = 0
        for updater in self.updaters:
            result = results[updater.name]
            for w in result.warnings:
                self._banner(f'{updater.title}: {w}')
            n_pending = len(result.pending())
            n_problems += len(result.errors())

            tk.Label(self.content, text=updater.title, font=self.f_title, bg=C['bg'], fg=C['text'],
                     anchor='w').pack(fill='x', pady=(18, 0))
            tk.Label(self.content, text=f'{updater.command}' + (f'  ·  {plural(n_pending, "update")}'
                                                                if n_pending else ''),
                     font=self.f_sub, bg=C['bg'], fg=C['muted'], anchor='w').pack(fill='x')
            groups: dict[str, list[UpdateItem]] = {}
            for item in result.items:
                groups.setdefault(item.group, []).append(item)
            if not groups:
                card = self._section('', 0)
                self._empty_row(card, 'Nothing to show.')
            for group, items in groups.items():
                items = sorted(items, key=lambda i: not i.is_pending)
                card = self._section(group.upper(), len(items))
                for item in items:
                    self._row(card, updater, item)

        n = len(self.pending)
        self._set_busy(False)
        if n_problems:
            self._set_header('problem', f'{plural(n_problems, "problem")} found',
                             (f'{plural(n, "update")} available. ' if n else '') + 'See the items marked Problem.')
        elif n:
            self._set_header('updates', f'{plural(n, "update")} available', 'Install them one at a time, or all at once.')
        else:
            self._set_header('ok', 'Your software is up to date', 'Every update source was checked.')

    # ---- widgets -----------------------------------------------------------
    def _banner(self, text: str) -> None:
        """
        Show a warning banner above the lists.

        Args:
            text: The warning.

        Returns:
            None.
        """
        f = tk.Frame(self.content, bg=C['amber_bg'], highlightthickness=1, highlightbackground='#e9d48a')
        f.pack(fill='x', pady=(0, 10))
        tk.Label(f, text='⚠  ' + text, bg=C['amber_bg'], fg=C['amber'], font=self.f_body,
                 anchor='w', justify='left', wraplength=700, padx=12, pady=8).pack(fill='x')

    def _section(self, text: str, count: int):
        """
        Add a section heading and an empty card for its rows.

        Args:
            text: The heading, empty for none.
            count: Number of rows, shown next to the heading.

        Returns:
            The card frame.
        """
        if text:
            f = tk.Frame(self.content, bg=C['bg'])
            f.pack(fill='x', pady=(10, 6))
            tk.Label(f, text=f'{text}  ·  {count}', font=self.f_small, bg=C['bg'], fg=C['muted']).pack(side='left')
        card = tk.Frame(self.content, bg=C['card'], highlightthickness=1, highlightbackground=C['border'])
        card.pack(fill='x')
        card.rows = 0
        return card

    def _empty_row(self, card, text: str) -> None:
        """
        Add a placeholder row to a card.

        Args:
            card: The card frame.
            text: The placeholder text.

        Returns:
            None.
        """
        tk.Label(card, text=text, font=self.f_body, bg=C['card'], fg=C['muted'],
                      anchor='w', padx=14, pady=12).pack(fill='x')

    def _row(self, card, updater: Updater, item: UpdateItem) -> None:
        """
        Add one item's row: chip, name, versions, detail, and an action button or status pill.

        Args:
            card: The card frame to add to.
            updater: The updater the item belongs to.
            item: The item.

        Returns:
            None.
        """
        if card.rows:
            tk.Frame(card, bg=C['border'], height=1).pack(fill='x', padx=12)
        card.rows += 1
        row = tk.Frame(card, bg=C['card'], padx=12, pady=9)
        row.pack(fill='x')

        chip, chip_color = CHIPS.get(updater.name, ('', C['muted']))
        tk.Label(row, text=chip, width=4, pady=5, fg='white', bg=chip_color, font=self.f_small).pack(side='left',
                                                                                                    anchor='n')
        right = tk.Frame(row, bg=C['card'])
        right.pack(side='right')
        text = tk.Frame(row, bg=C['card'], padx=12)
        text.pack(side='left', fill='x', expand=True)
        tk.Label(text, text=item.name, font=self.f_name, bg=C['card'], fg=C['text'], anchor='w').pack(fill='x')

        line = tk.Frame(text, bg=C['card'])
        if item.installed:
            tk.Label(line, text=item.installed, font=self.f_body, bg=C['card'], fg=C['muted']).pack(side='left')
        if item.available and item.available != item.installed:
            if item.installed:
                tk.Label(line, text='  →  ', font=self.f_body, bg=C['card'], fg=C['muted']).pack(side='left')
            tk.Label(line, text=item.available, font=self.f_body, bg=C['card'], fg=C['green']).pack(side='left')
        if line.winfo_children():
            line.pack(fill='x')
        if item.detail:
            fg = C['red'] if item.status == STATUS_ERROR else C['muted']
            tk.Label(text, text=item.detail, font=self.f_body, bg=C['card'], fg=fg, anchor='w',
                     justify='left', wraplength=520).pack(fill='x')
        error = tk.Label(text, font=self.f_body, bg=C['card'], fg=C['red'], anchor='w', justify='left',
                         wraplength=520)

        if not item.action:
            if item.status in PILLS:
                pill_text, fg, bg = PILLS[item.status]
                tk.Label(right, text=pill_text, font=self.f_small, fg=fg, bg=bg, padx=10, pady=4).pack()
            return

        is_update = item.status in (STATUS_UPDATE, STATUS_MISSING)
        btn = FlatButton(right, item.action, None, bg=C['blue'] if is_update else C['card'],
                         fg='white' if is_update else C['blue'], hover=C['blue_hi'] if is_update else C['grey_bg'],
                         font=self.f_btn, width=9)
        if not is_update:
            btn.configure(highlightthickness=1, highlightbackground=C['blue'])
        btn.pack()
        btn._command = lambda: self._run([(updater, item, btn, error)], recheck=updater.name != 'python_packages')
        if is_update:
            self.pending.append((updater, item, btn, error))

    # ---- updating ----------------------------------------------------------
    def _confirm(self, updater: Updater, items: list[UpdateItem]) -> bool:
        """
        Ask before an install that has warnings, e.g. firmware flashing.

        Args:
            updater: The updater about to install.
            items: The items about to be installed.

        Returns:
            True to go ahead.
        """
        notes = updater.install_notes(items)
        if updater.name != 'firmware' or not notes:
            return True
        names = '\n'.join(f'  • {i.name}' for i in items)
        return messagebox.askyesno('Flash firmware?', f'Flash new firmware to:\n{names}\n\n' + '\n'.join(notes),
                                   parent=self.root)

    def _run(self, rows: list[tuple[Updater, UpdateItem, FlatButton, object]], recheck: bool,
             done: Callable[[], None] | None = None) -> None:
        """
        Install one updater's items, in the background or in a terminal, and mark their rows.

        Args:
            rows: (updater, item, button, error label) of each item, all from one updater.
            recheck: Run the checks again afterwards (skipped when done is given).
            done: Called on the Tk thread when finished, instead of rechecking.

        Returns:
            None.
        """
        updater = rows[0][0]
        items = [r[1] for r in rows]
        if not self._confirm(updater, items):
            if done:
                done()
            return
        updater.answers = {key: messagebox.askyesno(updater.title, question, parent=self.root)
                           for key, question in updater.questions(items)}
        self.pending = [p for p in self.pending if p[2] not in {r[2] for r in rows}]
        for _, _, btn, error in rows:
            btn.set(text='Working…', bg=C['border'], fg=C['muted'], enabled=False)
            error.pack_forget()
        self._refresh_update_all()

        def worker() -> None:
            if any(i.needs_terminal for i in items):
                cmd = [shutil.which(updater.command) or updater.command, '--auto_install', '--yes',
                       '--only', *[i.key for i in items]]
                term = terminal_command(cmd)
                if term is None:
                    self.log(f'No terminal found. Run in a terminal: {shlex.join(cmd)}')
                    ok, last = False, 'No terminal window available; see details.'
                else:
                    self.log(f'Running in a terminal: {shlex.join(cmd)}')
                    ok = subprocess.call(term, env=dict(os.environ)) == 0
                    last = f'{updater.command} did not finish successfully; see its terminal output.'
            else:
                lines: list[str] = []

                def log(line: str) -> None:
                    lines.append(line)
                    self.log(line)
                try:
                    ok = updater.apply(items, log)
                except Exception as e:
                    ok, lines = False, lines + [str(e)]
                last = next((ln for ln in reversed(lines) if ln.strip()), 'Unknown error')

            def finish() -> None:
                for _, item, btn, error in rows:
                    btn.configure(highlightthickness=0)
                    if ok:
                        btn.set(text='✓ Done', bg=C['green_bg'], fg=C['green'], enabled=False)
                    else:
                        btn.set(text='Retry', bg=C['red'], fg='white', hover=C['red_hi'], enabled=True)
                        error.configure(text=f'{item.action} failed: {last}')
                        error.pack(fill='x', pady=(4, 0))
                if done:
                    done()
                elif recheck:
                    self.check()
            self._call_soon(finish)
        threading.Thread(target=worker, daemon=True).start()

    def update_all(self) -> None:
        """
        Install every pending update, one updater at a time in install order, then check again.

        Returns:
            None.
        """
        batches = []
        for updater in self.updaters:
            rows = [p for p in self.pending if p[0] is updater]
            if rows:
                batches.append(rows)
        self._set_header('working', 'Installing updates…', 'This may take a few minutes.')
        self._set_busy(True)

        def next_batch() -> None:
            if batches:
                self._run(batches.pop(0), recheck=False, done=next_batch)
            else:
                self.check()
        next_batch()


class FlatButton(tk.Label):
    """A flat, colored label that acts as a button, with a hover color."""

    def __init__(self, parent, text: str, command: Callable[[], None] | None, bg: str, fg: str = 'white',
                 hover: str | None = None, **kw) -> None:
        """
        Create the button.

        Args:
            parent: The parent widget.
            text: The button text.
            command: Called when clicked, or None.
            bg: Background color.
            fg: Text color.
            hover: Background color under the pointer, or None for bg.
            **kw: Other Label options (e.g. font, width).

        Returns:
            None.
        """
        super().__init__(parent, text=text, bg=bg, fg=fg, cursor='hand2', padx=14, pady=6, **kw)
        self._bg, self._hover, self._command, self._enabled = bg, hover or bg, command, True
        self.bind('<Enter>', lambda e: self._enabled and self.configure(bg=self._hover))
        self.bind('<Leave>', lambda e: self._enabled and self.configure(bg=self._bg))
        self.bind('<Button-1>', lambda e: self._enabled and self._command and self._command())

    def set(self, text: str | None = None, bg: str | None = None, fg: str | None = None,
            hover: str | None = None, enabled: bool | None = None) -> None:
        """
        Change the button's text, colors or enabled state.

        Args:
            text: New text, or None to keep it.
            bg: New background, or None to keep it.
            fg: New text color, or None to keep it.
            hover: New hover color, or None to keep it.
            enabled: New enabled state, or None to keep it.

        Returns:
            None.
        """
        if text is not None:
            self.configure(text=text)
        if bg is not None:
            self._bg = self._hover = bg
            self.configure(bg=bg)
        if hover is not None:
            self._hover = hover
        if fg is not None:
            self.configure(fg=fg)
        if enabled is not None:
            self._enabled = enabled
            self.configure(cursor='hand2' if enabled else 'arrow')
