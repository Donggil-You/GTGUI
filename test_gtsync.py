"""gtsync 검사: 파싱, 판정, chrony.conf 변환, 실행기, 역할별 단계. Tk 없음."""
import pytest

import gtsync as g

TRACKING = """Reference ID    : 7986D768 (121.134.215.104)
Stratum         : 3
Ref time (UTC)  : Tue Oct 13 07:54:23 2026
System time     : 0.000123456 seconds slow of NTP time
Last offset     : -0.000012345 seconds
RMS offset      : 0.000234567 seconds
Frequency       : 12.345 ppm slow
Residual freq   : +0.001 ppm
Skew            : 0.123 ppm
Root delay      : 0.012345678 seconds
Root dispersion : 0.001234567 seconds
Update interval : 64.5 seconds
Leap status     : Normal
"""
SOURCES = """MS Name/IP address         Stratum Poll Reach LastRx Last sample
===============================================================================
^* gtbot-pc.local                10   4   377    12   +123us[ +456us] +/- 2345us
^? 10.10.0.1                      0   4     0     -     +0ns[   +0ns] +/-    0ns
"""
CLIENTS = """Hostname                      NTP   Drop Int IntL Last     Cmd   Drop Int  Last
===============================================================================
192.168.10.31                  120      0   4   -    12       0      0   -     -
10.10.0.2                       15      0   3   -     -       0      0   -     -
"""
NMCLI_DEV = "wlp7s0:wifi:connected:HERO_MESH\neno1:ethernet:unavailable:\nlo:loopback:unmanaged:\n"
NMCLI_WIFI = "HERO_MESH:80\nHERO_MESH:55\n:30\nLab:70\n"
AVAHI = "+;wlp7s0;IPv4;gtbot-ntp;_ntp._udp;local\n=;wlp7s0;IPv4;gtbot-ntp;_ntp._udp;local;gtbot-pc.local;192.168.10.20;123;\n"


# ---- Task 1: 파싱과 판정 ----

def test_parse_tracking_signs():
    t = g.parse_tracking(TRACKING)
    assert t["leap"] == "Normal"
    assert t["stratum"] == 3
    assert t["last_offset_ms"] == pytest.approx(-0.012345)
    assert t["system_time_ms"] == pytest.approx(-0.123456)   # slow = 음수
    assert t["rms_offset_ms"] == pytest.approx(0.234567)
    assert g.parse_tracking("") == {}


def test_parse_sources_rows():
    rows = g.parse_sources(SOURCES)
    assert len(rows) == 2
    assert rows[0]["state"] == "*" and rows[0]["name"] == "gtbot-pc.local" and rows[0]["reach"] == "377"
    assert rows[1]["state"] == "?" and rows[1]["reach"] == "0"


def test_parse_clients():
    assert [(c["host"], c["last"]) for c in g.parse_clients(CLIENTS)] == [("192.168.10.31", 12), ("10.10.0.2", None)]


def test_parse_nmcli_devices_and_wifi():
    dev = g.parse_nmcli_devices(NMCLI_DEV)
    assert dev[0] == {"device": "wlp7s0", "type": "wifi", "state": "connected", "connection": "HERO_MESH"}
    assert g.parse_nmcli_wifi_list(NMCLI_WIFI) == [("HERO_MESH", 80), ("Lab", 70)]


def test_parse_avahi_browse():
    found = g.parse_avahi_browse(AVAHI)
    assert len(found) == 1
    assert found[0]["host"] == "gtbot-pc.local" and found[0]["addr"] == "192.168.10.20"


def test_judge_sync():
    t, s = g.parse_tracking(TRACKING), g.parse_sources(SOURCES)
    assert g.judge_sync(t, s)[0] == "ok"
    assert g.judge_sync(dict(t, last_offset_ms=25.0), s)[0] == "warn"
    assert g.judge_sync({}, [])[0] == "bad"
    assert g.judge_sync(t, [dict(r, state="?") for r in s])[0] == "warn"


def test_fmt_ms():
    assert g.fmt_ms(0.3) == "+0.3 ms"
    assert g.fmt_ms(-12.34) == "-12.3 ms"
    assert g.fmt_ms(None) == "-"


# ---- Task 2: chrony.conf 변환 ----

UBUNTU_CONF = """# Welcome to the chrony configuration file.
pool ntp.ubuntu.com        iburst maxsources 4
pool 0.ubuntu.pool.ntp.org iburst maxsources 1
# pool 1.ubuntu.pool.ntp.org iburst maxsources 1
server 192.168.10.20 iburst minpoll 2 maxpoll 4 prefer
keyfile /etc/chrony/chrony.keys
driftfile /var/lib/chrony/chrony.drift
makestep 1 3
rtcsync
"""


def _block(text):
    return text.split(g.BLOCK_BEGIN)[1].split(g.BLOCK_END)[0]


def test_render_client_comments_pools_and_adds_block():
    out = g.render_conf(UBUNTU_CONF, "surface", "gtbot-pc.local")
    assert "\n#pool ntp.ubuntu.com        iburst maxsources 4\n" in out
    assert "\n#server 192.168.10.20 iburst minpoll 2 maxpoll 4 prefer\n" in out
    assert "\n# pool 1.ubuntu.pool.ntp.org iburst maxsources 1\n" in out
    assert "##" not in out
    block = _block(out)
    for line in ("server gtbot-pc.local iburst minpoll 2 maxpoll 4 prefer", "makestep 1 3", "cmdallow", "bindcmdaddress 0.0.0.0"):
        assert "\n" + line + "\n" in block
    assert out.endswith(g.BLOCK_END + "\n")


def test_render_is_idempotent_and_replaces_server():
    once = g.render_conf(UBUNTU_CONF, "surface", "a.local")
    assert g.render_conf(once, "surface", "a.local") == once
    again = g.render_conf(once, "surface", "b.local")
    assert "a.local" not in again and "server b.local iburst" in again
    assert again.count(g.BLOCK_BEGIN) == 1


def test_render_server_keeps_user_lines():
    out = g.render_conf(UBUNTU_CONF, "server")
    assert "\npool ntp.ubuntu.com        iburst maxsources 4\n" in out
    assert "driftfile /var/lib/chrony/chrony.drift" in out
    block = _block(out)
    assert "\nallow\n" in block and "\nlocal stratum 10\n" in block
    assert g.render_conf(out, "server") == out


def test_conf_ok():
    assert not g.conf_ok(UBUNTU_CONF, "surface", "a.local")
    done = g.render_conf(UBUNTU_CONF, "surface", "a.local")
    assert g.conf_ok(done, "surface", "a.local")
    assert g.conf_ok(done.replace("rtcsync\n", "rtcsync\n# 내 메모\n"), "surface", "a.local")
    assert not g.conf_ok(done.replace("rtcsync\n", "rtcsync\nserver 1.2.3.4\n"), "surface", "a.local")
    assert not g.conf_ok(done, "surface", "b.local")


def test_avahi_xml():
    assert "_ntp._udp" in g.AVAHI_SERVICE_XML and "<port>123</port>" in g.AVAHI_SERVICE_XML


# ---- Task 3: 실행기와 설정 ----

def test_runner_dry_run_logs_and_masks():
    log = []
    r = g.Runner(dry_run=True, log=log.append)
    res = r.run(["nmcli", "dev", "wifi", "connect", "X", "password", "secret"], sudo=True)
    assert res.rc == 0
    assert "sudo nmcli dev wifi connect X password ***" in log[-1] and "secret" not in log[-1]
    assert g.write_root_file(r, "/etc/x", "abc").rc == 0 and "sudo tee /etc/x" in log[-1] and "abc" not in log[-1]
    n = len(log)
    assert r.run(["chronyc", "-n", "clients"], sudo=True, quiet=True).rc == 0 and len(log) == n   # quiet는 로그 없음


def test_runner_real_echo():
    r = g.Runner()
    assert r.run(["echo", "hi"]).out.strip() == "hi"
    assert r.run(["definitely-not-a-cmd-xyz"]).rc == 127
    assert r.run(["echo", "x"], sudo=True).rc != 0          # 비밀번호 없이는 sudo를 시도하지 않는다


def test_settings_roundtrip(tmp_path):
    p = tmp_path / "gtgui.json"
    s = g.Settings(role="surface", tether_iface="eth0", server_override="x.local")
    s.save(p)
    assert g.Settings.load(p) == s
    p.write_text("{broken")
    assert g.Settings.load(p) == g.Settings()
    assert g.Settings.load(tmp_path / "none.json").role == ""


# ---- Task 4: 역할별 단계 ----

class FakeSystem(g.System):
    def __init__(self, which=(), files=None, outputs=None):
        self._which, self.files, self.outputs = set(which), files or {}, outputs or {}

    def which(self, name):
        return "/usr/bin/" + name if name in self._which else None

    def read(self, path):
        return self.files.get(path)

    def hostname(self):
        return "robot1"

    def run(self, cmd, timeout=10):
        key = " ".join(cmd)
        for prefix, (rc, out) in self.outputs.items():
            if key.startswith(prefix):
                return g.Result(rc, out)
        return g.Result(1, "")


def _steps(role, system, settings=None, log=None):
    runner = g.Runner(dry_run=True, log=(log if log is not None else []).append)
    return {s.key: s for s in g.steps_for_role(role, settings or g.Settings(role=role), runner, system)}


ACTIVE = {"systemctl is-active chrony": (0, "active\n")}


def test_steps_order_per_role():
    assert list(_steps("server", FakeSystem())) == ["packages", "wifi", "tether", "chrony", "sync"]
    assert list(_steps("surface", FakeSystem())) == ["packages", "wifi", "discover", "chrony", "sync"]
    assert list(_steps("underwater", FakeSystem())) == ["packages", "tether", "chrony", "sync"]


def test_packages_check_and_apply_dry_run():
    log = []
    sysm = FakeSystem(outputs={"dpkg -s chrony": (1, ""), "dpkg -s": (0, "Status: install ok installed")})
    step = _steps("surface", sysm, log=log)["packages"]
    assert step.check()[0] == "bad" and "chrony" in step.check()[1]
    assert step.apply({})[0] and log[-1].endswith("install -y chrony") and "avahi-daemon" not in log[-1]   # 빠진 것만
    assert "sudo apt-get update" in log[-2]
    assert _steps("underwater", FakeSystem(outputs={"dpkg -s": (0, "")}))["packages"].check()[0] == "ok"


def test_wifi_na_without_nmcli():
    assert _steps("surface", FakeSystem())["wifi"].check()[0] == "na"
    sysm = FakeSystem(which=["nmcli"], outputs={"nmcli -t -f DEVICE,TYPE,STATE,CONNECTION device": (0, NMCLI_DEV)})
    assert _steps("surface", sysm)["wifi"].check() == ("ok", "HERO_MESH (wlp7s0)")
    off = FakeSystem(which=["nmcli"], outputs={"nmcli -t -f DEVICE,TYPE,STATE,CONNECTION device": (0, "wlp7s0:wifi:disconnected:\n")})
    assert _steps("surface", off)["wifi"].check()[0] == "bad"


def test_tether_check():
    sysm = FakeSystem(which=["nmcli"], outputs={"nmcli -g ipv4.addresses,connection.interface-name con show tether": (0, "10.10.0.2/24\nenx1\n"),
                                                "ip -4 -o addr show dev enx1": (0, "5: enx1    inet 10.10.0.2/24 brd 10.10.0.255 scope global\n")})
    st, detail = _steps("underwater", sysm, g.Settings(role="underwater", tether_iface="enx1"))["tether"].check()
    assert st == "ok" and "연결됨" in detail
    assert _steps("server", sysm, g.Settings(role="server", tether_iface="enx1"))["tether"].check()[0] == "bad"    # 10.10.0.1 이어야
    assert _steps("underwater", sysm, g.Settings(role="underwater", tether_iface="nope"))["tether"].check()[0] == "bad"   # 다른 인터페이스


AVAHI_TWO = AVAHI + "=;wlp7s0;IPv4;gtbot-ntp #2;_ntp._udp;local;robot1.local;192.168.10.204;123;\n"


def test_server_is_chosen_not_first_found():
    one = FakeSystem(which=["avahi-browse"], outputs={"avahi-browse": (0, AVAHI)})
    two = FakeSystem(which=["avahi-browse"], outputs={"avahi-browse": (0, AVAHI_TWO), "ping -c1 -W1 192.168.10.204": (0, "")})
    assert g.server_address("surface", g.Settings(server_override="x.local"), two) == "x.local"
    assert g.server_address("surface", g.Settings(), one) == "gtbot-pc.local"      # 한 대만 보이면 그것
    assert g.server_address("surface", g.Settings(), two) == ""                    # 여러 대면 대신 고르지 않는다
    assert g.server_address("surface", g.Settings(), FakeSystem(which=["avahi-browse"])) == ""
    assert g.server_address("underwater", g.Settings(), FakeSystem()) == "10.10.0.1"
    # 이 기계(robot1)와 호스트명이 같은 서버는 주소가 앞에 온다
    assert g.server_choices(two) == ["gtbot-pc.local  (192.168.10.20)", "192.168.10.204  (robot1.local)"]
    assert g.server_choices(FakeSystem()) == []


def test_discover_step_asks_then_keeps_the_choice():
    two = FakeSystem(which=["avahi-browse"], outputs={"avahi-browse": (0, AVAHI_TWO), "ping -c1 -W1 192.168.10.204": (0, "")})
    settings = g.Settings(role="surface")
    step = _steps("surface", two, settings)["discover"]
    assert step.inputs == ("server",)
    st, detail = step.check()
    assert st == "bad" and "2대" in detail
    assert step.apply({"server": " 192.168.10.204 "})[0] and settings.server_override == "192.168.10.204"
    assert step.check() == ("ok", "192.168.10.204")
    one = FakeSystem(which=["avahi-browse"], outputs={"avahi-browse": (0, AVAHI), "ping": (0, "")})
    assert _steps("surface", one)["discover"].check() == ("ok", "gtbot-pc.local (한 대만 보여 자동)")


def test_chrony_check_and_apply_writes_block():
    log = []
    found = {"avahi-browse": (0, AVAHI), **ACTIVE}
    step = _steps("surface", FakeSystem(which=["avahi-browse"], files={g.CHRONY_CONF: UBUNTU_CONF}, outputs=found), log=log)["chrony"]
    assert step.check()[0] == "bad"
    assert step.apply({})[0]
    joined = "\n".join(log)
    assert "sudo tee /etc/chrony/chrony.conf" in joined and "sudo systemctl restart chrony" in joined
    done = FakeSystem(which=["avahi-browse"], files={g.CHRONY_CONF: g.render_conf(UBUNTU_CONF, "surface", "gtbot-pc.local")}, outputs=found)
    assert _steps("surface", done)["chrony"].check()[0] == "ok"
    log2 = []
    sstep = _steps("server", FakeSystem(files={g.CHRONY_CONF: UBUNTU_CONF}, outputs=ACTIVE), log=log2)["chrony"]
    assert sstep.apply({})[0] and "tee /etc/avahi/services/gtbot-ntp.service" in "\n".join(log2)
    assert not _steps("surface", FakeSystem(files={g.CHRONY_CONF: UBUNTU_CONF}))["chrony"].apply({})[0]   # 서버 주소 없음


def test_client_table():
    sysm = FakeSystem(outputs={"chronyc -h 192.168.10.31": (0, TRACKING), "chronyc -h 10.10.0.2": (1, "")})
    rows = g.client_table(sysm, CLIENTS)
    assert [(r["host"], r["status"]) for r in rows] == [("192.168.10.31", "ok"), ("10.10.0.2", "bad")]
    assert rows[0]["offset_ms"] == pytest.approx(-0.012345) and rows[0]["last"] == 12


# ---- 최종 검토 반영 (Important로 재판정한 것) ----

class Spy(FakeSystem):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.calls = []

    def run(self, cmd, timeout=10):
        self.calls.append(list(cmd))
        return super().run(cmd, timeout)


def test_tracking_requires_leap_status():                      # M1: 오류 문장이 tracking으로 둔갑하지 않는다
    assert g.parse_tracking("시간 초과 3s: chronyc") == {}
    assert g.parse_tracking("506 Cannot talk to daemon") == {}


def test_clients_last_with_suffix():                            # M1: 25m, 2h 같은 접미사
    text = "Hostname NTP Drop Int IntL Last Cmd Drop Int Last\n====\n10.0.0.5 7 0 4 - 25m 0 0 - -\n10.0.0.6 7 0 4 - 2h 0 0 - -\n"
    assert [c["last"] for c in g.parse_clients(text)] == [1500, 7200]


def test_resolve_name_only_from_tab_line():                     # M2
    sysm = FakeSystem(which=["avahi-resolve-address"], outputs={
        "avahi-resolve-address 10.0.0.9": (0, "Failed to resolve address '10.0.0.9': Timeout reached\n"),
        "avahi-resolve-address 10.0.0.8": (0, "10.0.0.8\tagent1.local\n")})
    assert g.resolve_name(sysm, "10.0.0.9") == ""
    assert g.resolve_name(sysm, "10.0.0.8") == "agent1.local"


def test_strip_block_needs_both_markers():                      # M3: 끝 표시가 없어도 뒤 내용을 지우지 않는다
    broken = g.render_conf(UBUNTU_CONF, "surface", "a.local").replace(g.BLOCK_END + "\n", "")
    out = g.render_conf(broken, "surface", "a.local")
    assert "driftfile /var/lib/chrony/chrony.drift" in out and out.count(g.BLOCK_BEGIN) == 1
    assert g.render_conf(out, "surface", "a.local") == out


def test_settings_load_rejects_bad_shape(tmp_path):              # M4
    p = tmp_path / "c.json"
    for bad in ("[]", "null", '{"role": "robot"}', '{"role": null}', '{"role": "server", "tether_iface": 5}'):
        p.write_text(bad)
        s = g.Settings.load(p)
        assert s.role in ("", "server") and isinstance(s.tether_iface, str)
    assert g.Settings.load(p).role == "server"


def test_check_exception_is_contained():                         # M5
    class Boom(FakeSystem):
        def read(self, path):
            raise UnicodeDecodeError("utf-8", b"", 0, 1, "x")
    st, detail = _steps("server", Boom())["chrony"].check()
    assert st == "bad" and "검사 오류" in detail


def test_server_chrony_apply_restarts_before_avahi_and_opens_ufw():   # I4, M6
    log = []
    sysm = FakeSystem(which=["ufw"], files={g.CHRONY_CONF: UBUNTU_CONF}, outputs=ACTIVE)
    assert _steps("server", sysm, log=log)["chrony"].apply({})[0]
    joined = "\n".join(log)
    assert "sudo ufw allow 123/udp" in joined
    assert joined.index("sudo systemctl restart chrony") < joined.index("tee /etc/avahi")
    done = g.render_conf(UBUNTU_CONF, "server")
    assert _steps("server", FakeSystem(files={g.CHRONY_CONF: done}, outputs=ACTIVE))["chrony"].check()[0] == "bad"     # avahi 파일 없음
    assert _steps("server", FakeSystem(files={g.CHRONY_CONF: done, g.AVAHI_SERVICE: g.AVAHI_SERVICE_XML}, outputs=ACTIVE))["chrony"].check()[0] == "ok"


def test_runner_forgets_password_when_sudo_fails(monkeypatch):     # M7
    r = g.Runner()
    r.password = "x"
    monkeypatch.setattr(g.Runner, "_exec", staticmethod(lambda cmd, input=None, timeout=60: g.Result(1, "Sorry, try again.")))
    assert r.run(["true"], sudo=True).rc != 0 and r.password is None


def test_wifi_apply_writes_keyfile_without_password_in_argv():     # I1
    log = []
    step = _steps("surface", FakeSystem(which=["nmcli"]), log=log)["wifi"]
    assert step.apply({"ssid": "HERO MESH", "password": "secret"})[0]
    joined = "\n".join(log)
    assert "secret" not in joined
    assert "/etc/NetworkManager/system-connections/HERO MESH.nmconnection" in joined or "/etc/NetworkManager/system-connections/'HERO MESH.nmconnection'" in joined
    assert "sudo nmcli con reload" in joined and "sudo nmcli -w 45 con up id 'HERO MESH'" in joined
    key = g.wifi_keyfile("HERO MESH", "secret")
    assert "psk=secret" in key and "key-mgmt=wpa-psk" in key and "ssid=HERO MESH" in key and "autoconnect=true" in key
    assert "wifi-security" not in g.wifi_keyfile("Open", "")


def test_tether_configured_counts_even_without_cable():             # I2
    prof = {"nmcli -g ipv4.addresses,connection.interface-name con show tether": (0, "10.10.0.1/24\nenx1\n"),
            "ip -4 -o addr show dev enx1": (0, "")}
    st, detail = _steps("server", FakeSystem(which=["nmcli"], outputs=prof), g.Settings(role="server", tether_iface="enx1"))["tether"].check()
    assert st == "ok" and "케이블" in detail
    assert _steps("server", FakeSystem(which=["nmcli"]), g.Settings(role="server", tether_iface="enx1"))["tether"].check()[0] == "bad"
    assert "설정" in _steps("server", FakeSystem(which=["nmcli"]), g.Settings(role="server", tether_iface=""))["tether"].check()[1]
    assert g.Settings().tether_iface == ""                                                        # 기본값 없음(라이다 동글과 충돌)


def test_tether_apply_refuses_shared_interface():                   # I3
    log = []
    sysm = FakeSystem(which=["nmcli"], outputs={"nmcli -g NAME con show": (0, "ouster-os0\nHERO_MESH\n"),
                                                "nmcli -g connection.interface-name con show ouster-os0": (0, "enx1\n"),
                                                "nmcli -g connection.interface-name con show HERO_MESH": (0, "\n")})
    ok, detail = _steps("server", sysm, g.Settings(role="server", tether_iface="enx1"), log=log)["tether"].apply({})
    assert not ok and "ouster-os0" in detail and not any("con add" in l for l in log)
    free = FakeSystem(which=["nmcli"], outputs={"nmcli -g NAME con show": (0, "HERO_MESH\n"), "nmcli -g connection.interface-name con show HERO_MESH": (0, "\n")})
    assert _steps("server", free, g.Settings(role="server", tether_iface="enx2"), log=log)["tether"].apply({})[0]
    assert any("con add type ethernet ifname enx2 con-name tether" in l for l in log)


def test_steps_to_run_skips_unknown_and_ok():                       # I5
    steps = list(_steps("surface", FakeSystem()).values())
    status = {"packages": ("ok", ""), "wifi": ("bad", ""), "discover": ("bad", ""), "chrony": ("bad", "")}
    assert [s.key for s in g.steps_to_run(steps, status)] == ["wifi", "discover", "chrony"]
    assert g.steps_to_run(steps, {}) == []


def test_client_table_skips_loopback_stale_and_uses_quick_timeout():   # I7, I8
    text = CLIENTS + "127.0.0.1                        0      0   -   -     -       5      0   2     1\n"
    spy = Spy(outputs={"chronyc -h 192.168.10.31": (0, TRACKING), "chronyc -h 10.10.0.2": (1, "")})
    assert [r["host"] for r in g.client_table(spy, text)] == ["192.168.10.31", "10.10.0.2"]
    assert any(c[:3] == ["chronyc", "-h", "192.168.10.31"] and "retries" in " ".join(c) for c in spy.calls)
    old = "Hostname NTP Drop Int IntL Last Cmd Drop Int Last\n====\n10.0.0.7 3 0 4 - 2h 0 0 - -\n"
    spy2 = Spy()
    rows = g.client_table(spy2, old)
    assert rows[0]["status"] == "stale" and spy2.calls == []
