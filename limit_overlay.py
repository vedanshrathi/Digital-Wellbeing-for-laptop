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
        self.app_id = None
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
        self.quiz_button = ttk.Button(self.frame, text="Increase time today · quiz", command=self.quiz)
        self.quiz_button.pack(pady=5)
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
                self.progress.config(text="Emergency exit started. Keep this window open.")
                self.exit_button.config(text="Emergency exit in 60 seconds", state="disabled")
            except (ValueError, sqlite3.Error) as exc:
                log.exception("Could not start emergency exit")
                self.token = None
                self.progress.config(text=f"Could not start emergency exit: {exc}")

    def quiz(self):
        if not self.key or not self.app_id:
            return
        if self.quiz_window and self.quiz_window.winfo_exists():
            self.quiz_window.lift()
            return
        import limit_quiz
        import quiz
        from config import load_config

        cfg = load_config().quiz
        scope, target = self.key[:2]
        win = self.quiz_window = tk.Toplevel(self.root)
        win.title("Increase time today")
        win.attributes("-topmost", True)
        frame = ttk.Frame(win, padding=20)
        frame.pack(fill="both", expand=True)
        minutes = tk.IntVar(value=min(cfg.default_extra_mins, cfg.max_extra_mins))
        ttk.Label(frame, text="Extra minutes for today").pack(anchor="w")
        ttk.Spinbox(frame, from_=1, to=cfg.max_extra_mins, textvariable=minutes, width=8).pack(anchor="w")
        content = ttk.Frame(frame)
        content.pack(fill="both", expand=True)
        state = {}

        def close():
            win.destroy()
            if state.get("passed"):
                self.root.withdraw()

        win.protocol("WM_DELETE_WINDOW", close)

        def show_question():
            for child in content.winfo_children():
                child.destroy()
            index = state["index"]
            if index == limit_quiz.QUESTION_COUNT:
                try:
                    result = limit_quiz.finish(state["id"])
                except ValueError as exc:
                    ttk.Label(content, text=str(exc), wraplength=440).pack()
                    return
                state["passed"] = result["passed"]
                ttk.Label(content, text=f"{result['score']}/10 correct. " +
                          ("Time added for today." if result["passed"] else "Try again with new questions.")).pack(pady=10)
                if not result["passed"]:
                    ttk.Button(content, text="Try again", command=start).pack(pady=5)
                ttk.Button(content, text="Close", command=close).pack(pady=5)
                return
            question = state["questions"][index]
            ttk.Label(content, text=f"Question {index + 1} of 10 · Need 6 correct").pack(anchor="w", pady=8)
            ttk.Label(content, text=question["question"], wraplength=440).pack(anchor="w", pady=8)
            feedback = ttk.Label(content, wraplength=440)
            buttons = []

            def choose(selected):
                try:
                    result = limit_quiz.answer(state["id"], index, selected)
                except ValueError as exc:
                    feedback.config(text=str(exc))
                    return
                for button in buttons:
                    button.config(state="disabled")
                correct = question["options"][result["correct_index"]]
                feedback.config(text=("Correct. " if result["is_correct"] else "Incorrect. ") +
                                f"Correct answer: {correct}. {result['explanation']}")
                feedback.pack(anchor="w", pady=8)
                ttk.Button(content, text="Continue", command=advance).pack(anchor="w", pady=5)

            def advance():
                state["index"] += 1
                show_question()

            for i, option in enumerate(question["options"]):
                button = ttk.Button(content, text=str(option), command=lambda i=i: choose(i))
                button.pack(fill="x", pady=2)
                buttons.append(button)

        def start():
            try:
                amount = int(minutes.get())
                if not 1 <= amount <= cfg.max_extra_mins:
                    raise ValueError("Choose a valid number of minutes.")
                questions = quiz.generate_bodmas_questions(count=limit_quiz.QUESTION_COUNT)
                attempt = limit_quiz.start(self.app_id, scope, target, amount, questions)
            except (ValueError, tk.TclError, sqlite3.Error) as exc:
                for child in content.winfo_children():
                    child.destroy()
                ttk.Label(content, text=str(exc), wraplength=440).pack()
                ttk.Button(content, text="Try again", command=start).pack()
                return
            state.update(id=attempt["attempt_id"], questions=attempt["questions"], index=0)
            show_question()

        ttk.Button(content, text="Start 10-question quiz", command=start).pack(pady=10)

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
                self.app_id = req.get("app_id") or (req["target"] if req["scope"] == "app" else None)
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
                    # Repeated deiconification on Windows can interrupt mouse interaction.
                    if self.root.state() == "withdrawn":
                        self.root.deiconify()
                    if wait:
                        self.progress.config(text=f"Continue in {int(wait['remaining'] + 0.99)} seconds")
                    elif not self.token:
                        self.progress.config(text="")
                    if self.token:
                        state = limit_policy.emergency_step(self.token)
                        self.exit_button.config(text=f"Emergency exit in {int(state['remaining'] + 0.99)} seconds")
                        if state["remaining"] <= 0:
                            limit_policy.emergency_step(self.token, finish=True)
                            self.token = None
                            self.root.withdraw()
                    else:
                        if self.exit_button.cget("text") != "Emergency exit · wait 60 seconds" or self.exit_button.instate(["disabled"]):
                            self.exit_button.config(state="normal", text="Emergency exit · wait 60 seconds")
        except (ValueError, KeyError, OSError, sqlite3.Error, psutil.Error, tk.TclError, WIN32_ERROR):
            log.exception("Could not update limit window")
            self.token = None
            self.exit_button.config(state="normal", text="Emergency exit · wait 60 seconds")
            self.progress.config(text="The limit window could not update. Please try again.")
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
