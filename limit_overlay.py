"""A cooperative, keyboard-accessible limit window. No input hooks are installed."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
import tkinter as tk
from tkinter import ttk

import psutil

import db
import limit_policy
from config import RUNTIME_DIR

try:
    import pywintypes
except ImportError:
    WIN32_ERROR = OSError
else:
    WIN32_ERROR = pywintypes.error

log = logging.getLogger("limit-overlay")


def foreground_pid() -> int | None:
    if os.name != "nt":
        return None
    try:
        import win32gui
        import win32process

        return win32process.GetWindowThreadProcessId(win32gui.GetForegroundWindow())[1]
    except (ImportError, OSError, RuntimeError, WIN32_ERROR):
        return None


def monitor_rect(hwnd: int | None) -> tuple[int, int, int, int] | None:
    if os.name != "nt" or not hwnd:
        return None
    try:
        import win32api
        import win32con

        monitor = win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTONEAREST)
        return win32api.GetMonitorInfo(monitor)["Monitor"]
    except (ImportError, OSError, RuntimeError, WIN32_ERROR):
        return None


class LimitWindow:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.key = None
        self.token = None
        self.quiz_window = None
        self.rect = None
        self.idle_since = time.monotonic()
        root.withdraw()
        root.title("Digital Wellbeing — Time limit")
        root.attributes("-topmost", True)
        style = ttk.Style(root)
        style.theme_use("clam")
        dark = db.get_user_setting("theme", "dark") == "dark"
        bg, fg = ("#20242b", "#f5f6f8") if dark else ("#f4f6fa", "#18202b")
        root.configure(background=bg)
        style.configure("TFrame", background=bg)
        style.configure("TLabel", background=bg, foreground=fg)
        style.configure("TButton", background=bg, foreground=fg, padding=8)
        style.map("TButton", foreground=[("focus", fg)], background=[("active", "#526780")])
        style.configure("TRadiobutton", background=bg, foreground=fg)
        root.protocol("WM_DELETE_WINDOW", self.dismiss)
        self.frame = ttk.Frame(root, padding=30)
        self.frame.place(relx=0.5, rely=0.5, anchor="center")
        self.heading = ttk.Label(self.frame, font=("Segoe UI", 23, "bold"), wraplength=550)
        self.heading.pack(pady=12)
        self.message = ttk.Label(self.frame, font=("Segoe UI", 13), wraplength=550, justify="center")
        self.message.pack(pady=12)
        self.progress = ttk.Label(self.frame, font=("Segoe UI", 15))
        self.progress.pack(pady=8)
        self.uses = ttk.Label(self.frame)
        self.uses.pack(pady=4)
        self.quiz_button = ttk.Button(self.frame, text="Try an offline quiz", command=self.quiz)
        self.exit_button = ttk.Button(self.frame, text="Emergency exit · wait 60 seconds", command=self.emergency)
        self.exit_button.pack(pady=12)
        self.root.after(250, self.tick)

    def dismiss(self):
        # Closing this window never closes the limited application.
        self.root.withdraw()

    def emergency(self):
        if self.key and not self.token:
            try:
                self.token = limit_policy.emergency_start(self.key[0], self.key[1])
            except ValueError:
                self.token = None

    def quiz(self):
        if self.quiz_window and self.quiz_window.winfo_exists():
            self.quiz_window.lift()
            return
        from quiz import generate_bodmas_questions

        questions = generate_bodmas_questions(count=3)
        win = self.quiz_window = tk.Toplevel(self.root)
        win.title("Offline quiz")
        win.attributes("-topmost", True)
        frame = ttk.Frame(win, padding=20)
        frame.pack(fill="both", expand=True)
        answers = []
        for index, question in enumerate(questions, 1):
            ttk.Label(frame, text=f"{index}. {question['question']}", wraplength=450).pack(anchor="w", pady=5)
            var = tk.IntVar(value=-1)
            answers.append(var)
            for option, text in enumerate(question["options"]):
                ttk.Radiobutton(frame, text=str(text), variable=var, value=option).pack(anchor="w")
        result = ttk.Label(frame)
        def grade():
            score = sum(v.get() == q["correct_index"] for v, q in zip(answers, questions, strict=True))
            result.config(text=f"{score} of 3 correct. Your limit stays in effect.")
        ttk.Button(frame, text="Check answers", command=grade).pack(pady=8)
        result.pack()

    def position(self, hwnd):
        rect = monitor_rect(hwnd)
        if rect and rect != self.rect:
            left, top, right, bottom = rect
            self.root.geometry(f"{right-left}x{bottom-top}")
            self.root.update_idletasks()
            import win32gui
            handle = win32gui.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            win32gui.SetWindowPos(handle, 0, left, top, right-left, bottom-top, 0x0014)
            self.rect = rect
        elif not rect and self.rect is None:
            self.root.geometry("700x360")

    def tick(self):
        try:
            raw = db.get_runtime_state("limit_overlay_request")
            req = json.loads(raw) if raw else None
            if req and not psutil.pid_exists(req["parent"]):
                self.root.destroy()
                return
            if req and time.time() - req["updated"] > 15:
                req = None
            if not req:
                self.root.withdraw()
                self.key = self.token = None
                if (RUNTIME_DIR / "stop").exists() or time.monotonic() - self.idle_since > 15:
                    self.root.destroy()
                    return
            else:
                self.idle_since = time.monotonic()
                key = (req["scope"], req["target"], req["level"])
                if key != self.key:
                    self.key, self.token = key, None
                    self.uses.config(text=f"Emergency exits today: {limit_policy.emergency_uses_today()}")
                fg = foreground_pid()
                target = req.get("hwnd")
                if os.name == "nt" and fg != os.getpid():
                    try:
                        import win32process
                        target_pid = win32process.GetWindowThreadProcessId(target)[1] if target else None
                    except (ImportError, OSError, RuntimeError, WIN32_ERROR):
                        target_pid = None
                    visible = target_pid is not None and fg == target_pid
                else:
                    visible = True
                if not visible:
                    self.root.withdraw()
                    if self.quiz_window and self.quiz_window.winfo_exists():
                        self.quiz_window.destroy()
                else:
                    wait = limit_policy.wait_step(key[0], key[1]) if key[2] == "wait" else None
                    if wait and wait["completed"]:
                        self.root.withdraw()
                        self.root.after(250, self.tick)
                        return
                    self.heading.config(text=f"Time limit · {req['app']}")
                    self.message.config(text="Take a slow breath and pause." if key[2] == "wait"
                                        else "Your limit is reached. It stays in place until midnight.")
                    self.position(target)
                    self.root.deiconify()
                    if db.get_user_setting("limit_quiz_enabled", False):
                        self.quiz_button.pack(pady=5, before=self.exit_button)
                    else:
                        self.quiz_button.pack_forget()
                    if wait:
                        self.progress.config(text=f"Continue in {int(wait['remaining'] + 0.99)} seconds")
                    else:
                        self.progress.config(text="")
                    if self.token:
                        state = limit_policy.emergency_step(self.token)
                        self.exit_button.config(text=f"Emergency exit in {int(state['remaining'] + 0.99)} seconds")
                        if state["remaining"] <= 0:
                            limit_policy.emergency_step(self.token, finish=True)
                            self.token = None
                            self.root.withdraw()
                    else:
                        self.exit_button.config(text="Emergency exit · wait 60 seconds")
        except (ValueError, KeyError, OSError, sqlite3.Error, psutil.Error, tk.TclError, WIN32_ERROR):
            log.exception("Could not update limit window")
            self.root.withdraw()
            self.token = None
        self.root.after(250, self.tick)


def main():
    db.set_runtime_state("limit_overlay_pid", os.getpid())
    try:
        root = tk.Tk()
        LimitWindow(root)
        root.mainloop()
    finally:
        db.set_runtime_state("limit_overlay_pid", None)


if __name__ == "__main__":
    main()
