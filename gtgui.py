#!/usr/bin/env python3
"""GTGUI — 시계 동기 창. 이 기계 위에서 띄워 역할별 체크리스트를 맞추고 동기 상태를 본다.

    python3 gtgui.py [--role server|surface|underwater] [--dry-run] [--smoke]

--role    설정 파일을 무시하고 이 역할로 띄운다(저장하지 않음).
--dry-run 시스템을 바꾸는 명령은 실행하지 않고 로그에만 찍는다. 메뉴 [명령 보기]와 같다.
--smoke   검사 한 바퀴 뒤 결과를 stdout에 찍고 닫는다(자동 확인용).
"""
from __future__ import annotations

import argparse
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

import gtsync as g

COLOR = {"ok": "#2e7d32", "warn": "#ef6c00", "bad": "#c62828", "na": "#9e9e9e", "stale": "#9e9e9e", "": "#9e9e9e"}
LABEL = {"ok": "됨", "warn": "주의", "bad": "안 됨", "na": "해당 없음", "stale": "오래됨"}
TABLE_EVERY = 6   # 로봇 표는 poll 여섯 번(30 s)에 한 번. 매번 sudo라 auth.log에 줄이 남는다.


class RoleDialog(tk.Toplevel):
    def __init__(self, master):
        super().__init__(master)
        self.title("역할 선택")
        self.result = None
        ttk.Label(self, text="이 기계는 무엇인가?", padding=10).pack()
        for role in g.ROLES:
            ttk.Button(self, text=g.ROLE_LABEL[role], width=20, command=lambda r=role: self._pick(r)).pack(padx=10, pady=4)
        ttk.Label(self, text="", padding=4).pack()
        self.transient(master)
        self.grab_set()
        master.wait_window(self)

    def _pick(self, role):
        self.result = role
        self.destroy()


class WifiDialog(tk.Toplevel):
    """SSID 목록은 워커가 채운다. result = {"ssid", "password"} 또는 None."""

    def __init__(self, app):
        super().__init__(app)
        self.title("Wi-Fi 연결")
        self.result = None
        frm = ttk.Frame(self, padding=10)
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text="SSID").grid(row=0, column=0, sticky="w")
        self.ssid = ttk.Combobox(frm, width=32, values=["검색 중…"])
        self.ssid.grid(row=0, column=1, pady=2)
        ttk.Label(frm, text="비밀번호").grid(row=1, column=0, sticky="w")
        self.pw = ttk.Entry(frm, width=34, show="*")
        self.pw.grid(row=1, column=1, pady=2)
        btns = ttk.Frame(frm)
        btns.grid(row=2, column=0, columnspan=2, pady=6)
        ttk.Button(btns, text="연결", command=self._ok).pack(side="left", padx=4)
        ttk.Button(btns, text="취소", command=self.destroy).pack(side="left", padx=4)
        app.submit(g.wifi_list, (app.system,), self._fill)
        self.transient(app)
        self.grab_set()
        app.wait_window(self)

    def _fill(self, found):
        if not self.winfo_exists():
            return
        names = [s for s, _sig in (found or [])]
        self.ssid["values"] = names or ["(검색 결과 없음 — 직접 입력)"]
        self.ssid.set(names[0] if names else "")

    def _ok(self):
        ssid = self.ssid.get().strip()
        if not ssid or ssid.startswith("(") or ssid.startswith("검색"):
            messagebox.showwarning("Wi-Fi", "SSID를 고르거나 적어 달라", parent=self)
            return
        self.result = {"ssid": ssid, "password": self.pw.get()}
        self.destroy()


class ServerDialog(tk.Toplevel):
    """보이는 서버 목록은 워커가 채운다. 고르거나 주소를 직접 적는다. result = {"server"} 또는 None."""

    def __init__(self, app):
        super().__init__(app)
        self.title("서버 고르기")
        self.result = None
        frm = ttk.Frame(self, padding=10)
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text="시각을 받을 서버 (목록에 없으면 주소를 직접 적는다)").pack(anchor="w")
        self.server = ttk.Combobox(frm, width=48, values=["검색 중…"])
        self.server.set(app.settings.server_override)
        self.server.pack(pady=4)
        btns = ttk.Frame(frm)
        btns.pack(pady=6)
        ttk.Button(btns, text="고르기", command=self._ok).pack(side="left", padx=4)
        ttk.Button(btns, text="취소", command=self.destroy).pack(side="left", padx=4)
        app.submit(g.server_choices, (app.system,), self._fill)
        self.transient(app)
        self.grab_set()
        app.wait_window(self)

    def _fill(self, found):
        if not self.winfo_exists():
            return
        self.server["values"] = found or ["(보이는 서버 없음 — 직접 입력)"]
        if not self.server.get().strip() and len(found or []) == 1:    # 여러 대면 비워 둔다: 사람이 고른다
            self.server.set(found[0])

    def _ok(self):
        words = self.server.get().split()
        if not words or words[0].startswith("(") or words[0].startswith("검색"):
            messagebox.showwarning("서버", "서버를 고르거나 주소를 적어 달라", parent=self)
            return
        self.result = {"server": words[0]}      # 목록의 줄은 '<주소>  (<다른 표기>)': 첫 낱말만 쓴다
        self.destroy()


class App(tk.Tk):
    def __init__(self, settings: g.Settings, dry_run=False, smoke=False, save_settings=True):
        super().__init__()
        self.title("GTGUI 시계 동기")
        self.settings, self.smoke, self.save_settings = settings, smoke, save_settings
        self.system = g.System()
        self.runner = g.Runner(dry_run=dry_run, log=lambda s: self.results.put((self.log, s)))
        self.jobs, self.results = queue.Queue(), queue.Queue()
        self.steps, self.rows, self.status, self.names = [], {}, {}, {}
        self.checked_once, self.poll_count, self.started = False, 0, time.time()
        self.polling, self.table_busy = False, False
        self.dry_var = tk.BooleanVar(value=dry_run)
        self._build()
        threading.Thread(target=self._worker, daemon=True).start()
        self.after(100, self._drain)
        self.after(g.POLL_SECONDS * 1000, self._poll)
        if settings.role:
            self.load_role()
        if smoke:
            self.after(500, self._smoke_exit)

    # ---- 창 ----
    def _build(self):
        menu = tk.Menu(self)
        m = tk.Menu(menu, tearoff=0)
        m.add_command(label="역할 바꾸기…", command=self.change_role)
        m.add_command(label="설정… (테더 인터페이스, 서버 주소)", command=self.edit_settings)
        m.add_command(label="sudo 비밀번호 입력…", command=self.ensure_password)
        m.add_checkbutton(label="명령 보기 (실행하지 않음)", variable=self.dry_var, command=self._toggle_dry)
        m.add_separator()
        m.add_command(label="로그 지우기", command=lambda: self._set_text(self.logbox, ""))
        menu.add_cascade(label="메뉴", menu=m)
        self.config(menu=menu)

        self.head = ttk.Label(self, font=("", 12, "bold"), padding=(10, 8))
        self.head.pack(anchor="w")

        top = ttk.Frame(self, padding=(10, 0))
        top.pack(fill="x")
        ttk.Button(top, text="전부 맞추기", command=self.run_all).pack(side="left")
        ttk.Button(top, text="다시 검사", command=self.check_all).pack(side="left", padx=6)
        self.hint = ttk.Label(top, text="")
        self.hint.pack(side="left", padx=10)

        self.list = ttk.Frame(self, padding=10)
        self.list.pack(fill="x")

        sync = ttk.LabelFrame(self, text="동기 상태", padding=10)
        sync.pack(fill="both", expand=True, padx=10, pady=4)
        self.sync_label = tk.Label(sync, text="-", font=("", 14, "bold"), fg="white", bg=COLOR[""], padx=10, pady=8, anchor="w")
        self.sync_label.pack(fill="x")
        sb = ttk.Frame(sync)
        sb.pack(fill="x", pady=4)
        self.btn_step = ttk.Button(sb, text="지금 맞추기", command=self.step_now)
        self.btn_step.pack(side="left")
        self.btn_restart = ttk.Button(sb, text="chrony 재시작", command=self.restart_chrony)
        self.btn_restart.pack(side="left", padx=6)
        self.table_note = ttk.Label(sync, text="")
        self.table_note.pack(anchor="w")
        cols = ("host", "name", "last", "offset", "leap", "status")
        self.table = ttk.Treeview(sync, columns=cols, show="headings", height=6)
        for c, w, t in zip(cols, (140, 220, 90, 100, 110, 80), ("주소", "이름", "마지막 질문", "오프셋", "Leap", "상태")):
            self.table.heading(c, text=t)
            self.table.column(c, width=w, anchor="w")
        for st, color in COLOR.items():
            if st:
                self.table.tag_configure(st, foreground=color)

        self.logbox = tk.Text(self, height=9, state="disabled", wrap="word")
        self.logbox.pack(fill="both", expand=True, padx=10, pady=(0, 10))

    def _set_text(self, box, text):
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.insert("end", text)
        box.configure(state="disabled")

    def log(self, text):
        self.logbox.configure(state="normal")
        self.logbox.insert("end", time.strftime("%H:%M:%S ") + str(text) + "\n")
        self.logbox.see("end")
        self.logbox.configure(state="disabled")

    def load_role(self):
        role = self.settings.role
        self.steps = g.steps_for_role(role, self.settings, self.runner, self.system)
        host = self.system.hostname()
        self.head.configure(text=f"역할: {g.ROLE_LABEL[role]}   기계: {host}" + (f"   ({host}.local)" if role == "server" else ""))
        for w in self.list.winfo_children():
            w.destroy()
        self.rows, self.status = {}, {}
        for i, s in enumerate(self.steps):
            dot = tk.Label(self.list, text="●", fg=COLOR[""], font=("", 14))
            dot.grid(row=i, column=0, sticky="w")
            ttk.Label(self.list, text=s.title, font=("", 10, "bold"), width=16).grid(row=i, column=1, sticky="w")
            detail = ttk.Label(self.list, text="검사 전", wraplength=560)
            detail.grid(row=i, column=2, sticky="w", padx=6)
            btn = ttk.Button(self.list, text="실행" if s.apply else "다시 검사", command=lambda st=s: self.run_step(st))
            btn.grid(row=i, column=3, sticky="e", padx=4, pady=2)
            self.rows[s.key] = (dot, detail, btn)
        self.list.columnconfigure(2, weight=1)
        if role == "server":
            self.btn_step.pack_forget()
            self.table.pack(fill="both", expand=True)
            self.table_note.configure(text="로봇 표: 이 PC에 시각을 물어본 기계들. 읽으려면 sudo 비밀번호가 필요하다.")
        else:
            self.table.pack_forget()
            self.table_note.configure(text="")
            if not self.btn_step.winfo_manager():      # 서버였다가 로봇으로 바꾸면 버튼을 되돌린다
                self.btn_step.pack(side="left", before=self.btn_restart)
        self.check_all()

    # ---- 워커 ----
    def _worker(self):
        while True:
            fn, args, cb = self.jobs.get()
            try:
                res = fn(*args)
            except Exception as e:      # 워커는 죽지 않는다. 창에 한 줄 남긴다.
                res = e
            self.results.put((cb, res))

    def _drain(self):
        # 먼저 다시 예약한다. 콜백이 모달 창(wait_window)을 열어 중첩 루프에 들어가도 결과 펌프가 계속 돈다.
        self.after(100, self._drain)
        try:
            while True:
                cb, res = self.results.get_nowait()
                if isinstance(res, Exception):
                    self.log(f"오류: {res!r}")
                    res = None
                try:
                    cb(res)
                except Exception as e:
                    self.log(f"창 오류: {e!r}")
        except queue.Empty:
            pass

    def submit(self, fn, args, cb):
        self.jobs.put((fn, args, cb))

    # ---- 검사 ----
    def set_row(self, key, state, detail):
        self.status[key] = (state, detail)
        dot, lab, _btn = self.rows[key]
        dot.configure(fg=COLOR.get(state, COLOR[""]))
        lab.configure(text=f"[{LABEL.get(state, state)}] {detail}")
        if key == "sync":
            # chrony 단계가 안 된 상태의 "동기됨"은 다른 서버(인터넷 등)를 따르는 것이라 초록으로 치지 않는다.
            chrony_ok = self.status.get("chrony", ("bad", ""))[0] == "ok"
            self.sync_label.configure(text=("" if chrony_ok else "(chrony 설정 전) ") + detail,
                                      bg=COLOR["ok"] if (state == "ok" and chrony_ok) else COLOR["bad"])

    def check_all(self, after=None):
        steps = list(self.steps)

        def job():
            return [(s.key,) + tuple(s.check()) for s in steps]

        def cb(res):
            for key, state, detail in (res or []):
                if key in self.rows:
                    self.set_row(key, state, detail)
            self.checked_once = True
            bad = [s.title for s in self.steps if self.status.get(s.key, ("bad", ""))[0] == "bad"]
            self.hint.configure(text=("안 된 것: " + ", ".join(bad)) if bad else "전부 됨")
            if after:
                after()

        self.submit(job, (), cb)

    def _poll(self):
        self.after(g.POLL_SECONDS * 1000, self._poll)
        if not self.steps or not self.checked_once:
            return
        if not self.polling:                      # 앞 감시가 안 끝났으면 쌓지 않는다
            self.polling = True
            polled = [s for s in self.steps if s.poll]

            def cb(res):
                self.polling = False
                for k, st, d in (res or []):
                    if k in self.rows:
                        self.set_row(k, st, d)

            self.submit(lambda: [(s.key,) + tuple(s.check()) for s in polled], (), cb)
        self.poll_count += 1
        if self.settings.role == "server" and self.poll_count % TABLE_EVERY == 0:
            self.refresh_table()

    def refresh_table(self):
        if self.runner.password is None and not self.runner.dry_run:
            self.table_note.configure(text="로봇 표: sudo 비밀번호가 없어 읽지 못함 (메뉴 → sudo 비밀번호 입력)")
            return
        if self.table_busy:
            return
        self.table_busy = True

        def job():
            r = self.runner.run(["chronyc", "-n", "clients"], sudo=True, timeout=10, quiet=True)
            if r.rc != 0:
                return r.out.strip()
            rows = g.client_table(self.system, r.out, self.names)
            for row in rows:
                if not row["name"] and row["host"] not in self.names:
                    self.names[row["host"]] = g.resolve_name(self.system, row["host"])
                    row["name"] = self.names[row["host"]]
            return rows

        def cb(rows):
            self.table_busy = False
            if isinstance(rows, str):
                self.table_note.configure(text="로봇 표: 읽기 실패 — " + rows[-80:])
                return
            self.table.delete(*self.table.get_children())
            for r in rows or []:
                last = "-" if r["last"] is None else f"{r['last']} s 전"
                self.table.insert("", "end", values=(r["host"], r["name"], last, g.fmt_ms(r["offset_ms"]), r["leap"] or "-",
                                                     LABEL.get(r["status"], r["status"])), tags=(r["status"],))
            self.table_note.configure(text=f"로봇 표: {len(rows or [])}대 (갱신 {time.strftime('%H:%M:%S')}). 빨강은 로봇 쪽에 cmdallow가 없거나 꺼진 것.")

        self.submit(job, (), cb)

    # ---- 실행 ----
    def ensure_password(self) -> bool:
        if self.runner.dry_run or self.runner.password is not None:
            return True
        while True:
            pw = simpledialog.askstring("sudo", "이 기계의 sudo 비밀번호 (메모리에만 둔다)", show="*", parent=self)
            if pw is None:
                return False
            if self.runner.set_password(pw):
                self.log("sudo 확인됨")
                if self.settings.role == "server":
                    self.refresh_table()
                return True
            messagebox.showerror("sudo", "비밀번호가 틀렸다", parent=self)

    def run_step(self, step: g.Step, then=None):
        done = then or (lambda ok: None)
        if step.apply is None:
            self.check_all(after=lambda: done(True))
            return
        if step.sudo and not self.ensure_password():
            self.log(f"[{step.title}] sudo 비밀번호 없이 건너뜀")
            done(False)
            return
        params = {}
        dialog = WifiDialog if "ssid" in step.inputs else ServerDialog if "server" in step.inputs else None
        if dialog:
            params = dialog(self).result
            if params is None:
                done(False)
                return
        self.set_row(step.key, "warn", "실행 중…")
        self.log(f"[{step.title}] 실행")

        def cb(res):
            ok, detail = res if res else (False, "오류 (위 로그 참고)")
            if ok and "server" in step.inputs:
                self._save()        # 고른 서버는 설정 파일에 남아 다음에 띄워도 그대로다
            self.log(f"[{step.title}] {'완료' if ok else '실패'}: {detail}")
            self.check_all(after=lambda: done(ok))

        self.submit(step.apply, (params,), cb)

    def run_all(self):
        # 먼저 새로 검사하고 그 결과로 실행 목록을 만든다. 첫 검사 전에 눌러도 이미 된 단계를 다시 돌리지 않는다.
        self.log("[전부 맞추기] 검사 중…")
        self.check_all(after=self._run_pending)

    def _run_pending(self):
        pending = g.steps_to_run(self.steps, self.status)
        if not pending:
            self.log("[전부 맞추기] 할 것이 없다")
            return
        self.log("[전부 맞추기] " + ", ".join(s.title for s in pending))

        def next_step(ok=True):
            if not ok:
                self.log("[전부 맞추기] 실패한 곳에서 멈춤")
                return
            while pending and self.status.get(pending[0].key, ("", ""))[0] != "bad":
                pending.pop(0)
            if not pending:
                self.log("[전부 맞추기] 끝")
                return
            self.run_step(pending.pop(0), then=next_step)

        next_step(True)

    def step_now(self):
        if not self.ensure_password():
            return

        def job():
            self.runner.run(["chronyc", "makestep"], sudo=True)
            return self.runner.run(["chronyc", "burst", "4/4"], sudo=True)

        self.submit(job, (), lambda r: self.log("[지금 맞추기] " + (("끝" if r.rc == 0 else "실패") if r else "오류")))

    def restart_chrony(self):
        if not self.ensure_password():
            return

        def cb(r):
            self.log("[chrony 재시작] " + (("끝" if r.rc == 0 else "실패") if r else "오류"))
            self.check_all()

        self.submit(lambda: self.runner.run(["systemctl", "restart", "chrony"], sudo=True, timeout=30), (), cb)

    # ---- 메뉴 ----
    def change_role(self):
        role = RoleDialog(self).result
        if role:
            self.settings.role = role
            self._save()
            self.load_role()

    def edit_settings(self):
        iface = simpledialog.askstring("설정", "테더 이더넷 인터페이스 이름 (`ip link`로 확인)", initialvalue=self.settings.tether_iface, parent=self)
        if iface is None:
            return
        srv = simpledialog.askstring("설정", "서버 주소 (수상은 [서버 고르기]에서 고른 것. 비우면 수상은 한 대만 보일 때 그것, 수중은 10.10.0.1)",
                                     initialvalue=self.settings.server_override, parent=self)
        if srv is None:
            return
        self.settings.tether_iface, self.settings.server_override = iface.strip(), srv.strip()
        self._save()
        self.load_role()

    def _save(self):
        if self.save_settings:
            self.settings.save()

    def _toggle_dry(self):
        self.runner.dry_run = self.dry_var.get()
        self.log("명령 보기 " + ("켬: 실행하지 않고 명령만 찍는다" if self.runner.dry_run else "끔"))

    def _smoke_exit(self):
        if self.checked_once or time.time() - self.started > 20:
            for s in self.steps:
                st, detail = self.status.get(s.key, ("", "검사 못 함"))
                print(f"{s.key} {st} {detail}")
            self.destroy()
        else:
            self.after(500, self._smoke_exit)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--role", choices=g.ROLES)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--smoke", action="store_true")
    a = ap.parse_args(argv)
    settings = g.Settings.load()
    save = a.role is None
    if a.role:
        settings.role = a.role
    app = App(settings, dry_run=a.dry_run, smoke=a.smoke, save_settings=save)
    if not settings.role:
        role = RoleDialog(app).result
        if not role:
            app.destroy()
            return 0
        settings.role = role
        settings.save()
        app.load_role()
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
