"""Tk 없는 시계 동기 논리: chronyc·nmcli·avahi 출력 파싱, 동기 판정, chrony.conf 변환, sudo 실행기, 역할별 단계.

절차의 원본은 multi_marker_control/docs/time-sync.md 다. Python 3.8 표준 라이브러리만 쓴다.
"""
from __future__ import annotations

import json
import re
import shlex
import shutil
import socket
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Optional

OFFSET_OK_MS = 20.0          # 이 안이면 "동기됨"
POLL_SECONDS = 5
TETHER_IP = {"server": "10.10.0.1", "underwater": "10.10.0.2"}
TETHER_SERVER = "10.10.0.1"
CHRONY_CONF = "/etc/chrony/chrony.conf"
AVAHI_SERVICE = "/etc/avahi/services/gtbot-ntp.service"
ROLES = ("server", "surface", "underwater")
ROLE_LABEL = {"server": "서버(PC)", "surface": "수상 로봇", "underwater": "수중 로봇"}


# ---- 출력 파싱 ----

def _int_or_none(s: str):
    return int(s) if s.lstrip("-").isdigit() and s != "-" else None


_UNIT_S = {"m": 60, "h": 3600, "d": 86400, "y": 365 * 86400}


def _duration_s(s: str):
    """chronyc의 '12', '25m', '2h' → 초. '-'나 모르는 꼴은 None."""
    if s.isdigit():
        return int(s)
    if len(s) > 1 and s[:-1].isdigit() and s[-1] in _UNIT_S:
        return int(s[:-1]) * _UNIT_S[s[-1]]
    return None


def _seconds_to_ms(value: str):
    """'0.000123 seconds slow of NTP time' / '-0.00001 seconds' → ms. slow는 음수."""
    m = re.match(r"\s*([+-]?\d+(?:\.\d+)?)\s*seconds(?:\s+(fast|slow))?", value)
    if not m:
        return None
    ms = float(m.group(1)) * 1000.0
    return -ms if m.group(2) == "slow" else ms


def parse_tracking(text: str) -> dict:
    """`chronyc tracking` → ref_id, stratum, leap, last_offset_ms, system_time_ms, rms_offset_ms. 빈 입력은 {}."""
    raw = {}
    for line in text.splitlines():
        key, sep, val = line.partition(":")
        if sep:
            raw[key.strip()] = val.strip()
    if "Leap status" not in raw:       # 오류 문장('시간 초과 3s: chronyc', '506 …')은 tracking이 아니다
        return {}
    return {
        "ref_id": raw.get("Reference ID"),
        "stratum": _int_or_none(raw.get("Stratum", "-")),
        "leap": raw.get("Leap status"),
        "last_offset_ms": _seconds_to_ms(raw.get("Last offset", "")),
        "system_time_ms": _seconds_to_ms(raw.get("System time", "")),
        "rms_offset_ms": _seconds_to_ms(raw.get("RMS offset", "")),
    }


_SOURCE_RE = re.compile(r"^([\^=#])([*+\-?x~])\s+(\S+)\s+(\d+)\s+(-?\d+)\s+(\d+)\s+(\S+)\s*(.*)$")


def parse_sources(text: str) -> list:
    """`chronyc sources` 표의 줄들. state '*'가 지금 따르는 서버다."""
    rows = []
    for line in text.splitlines():
        m = _SOURCE_RE.match(line)
        if m:
            rows.append({"mode": m.group(1), "state": m.group(2), "name": m.group(3), "stratum": int(m.group(4)),
                         "poll": int(m.group(5)), "reach": m.group(6), "last_rx": m.group(7), "sample": m.group(8).strip()})
    return rows


def parse_clients(text: str) -> list:
    """`chronyc clients` 표 → host, ntp(요청 수), last(마지막 NTP 요청 뒤 초, 없으면 None)."""
    rows, after_sep = [], False
    for line in text.splitlines():
        if line.startswith("==="):
            after_sep = True
            continue
        tok = line.split()
        if after_sep and len(tok) >= 6:
            rows.append({"host": tok[0], "ntp": _int_or_none(tok[1]), "last": _duration_s(tok[5])})
    return rows


def _unescape(s: str) -> str:
    return s.replace("\\:", ":")


def parse_nmcli_devices(text: str) -> list:
    """`nmcli -t -f DEVICE,TYPE,STATE,CONNECTION device`."""
    rows = []
    for line in text.splitlines():
        parts = line.split(":", 3)
        if len(parts) == 4:
            rows.append({"device": parts[0], "type": parts[1], "state": parts[2], "connection": _unescape(parts[3])})
    return rows


def parse_nmcli_wifi_list(text: str) -> list:
    """`nmcli -t -f SSID,SIGNAL dev wifi list` → [(ssid, 최대 신호)], 신호 내림차순. 빈 SSID 제외."""
    best = {}
    for line in text.splitlines():
        ssid, sep, sig = line.rpartition(":")
        if not sep or not ssid or not sig.isdigit():
            continue
        ssid = _unescape(ssid)
        best[ssid] = max(best.get(ssid, -1), int(sig))
    return sorted(best.items(), key=lambda kv: (-kv[1], kv[0]))


def parse_avahi_browse(text: str) -> list:
    """`avahi-browse -rtp _ntp._udp`의 '=' 줄 → name, host, addr, port. IPv4 먼저, host당 하나."""
    found, seen = [], set()
    lines = [l.split(";") for l in text.splitlines() if l.startswith("=")]
    for f in sorted(lines, key=lambda f: f[2] != "IPv4"):
        if len(f) >= 9 and f[6] not in seen:
            seen.add(f[6])
            found.append({"name": f[3], "host": f[6], "addr": f[7], "port": f[8]})
    return found


# ---- chrony.conf 변환 ----

BLOCK_BEGIN = "# gtgui begin"
BLOCK_END = "# gtgui end"

AVAHI_SERVICE_XML = """<?xml version="1.0" standalone='no'?>
<!DOCTYPE service-group SYSTEM "avahi-service.dtd">
<service-group>
  <name>gtbot-ntp</name>
  <service>
    <type>_ntp._udp</type>
    <port>123</port>
  </service>
</service-group>
"""


def block_lines(role: str, server: str = "") -> list:
    """역할별로 우리가 넣는 줄. 문서 1~3절과 같다."""
    if role == "server":
        return ["allow", "local stratum 10"]
    return [f"server {server} iburst minpoll 2 maxpoll 4 prefer", "makestep 1 3", "cmdallow", "bindcmdaddress 0.0.0.0"]


def _strip_block(lines: list) -> list:
    """BEGIN~END를 뗀다. 짝이 안 맞으면(누가 한 줄을 지웠으면) 표시 줄만 떼고 내용은 남긴다."""
    stripped = [l.strip() for l in lines]
    if BLOCK_BEGIN in stripped and BLOCK_END in stripped:
        b, e = stripped.index(BLOCK_BEGIN), stripped.index(BLOCK_END)
        if b < e:
            return lines[:b] + lines[e + 1:]
    return [l for l in lines if l.strip() not in (BLOCK_BEGIN, BLOCK_END)]


def render_conf(text: str, role: str, server: str = "") -> str:
    """기존 gtgui 블록을 떼고, 로봇이면 블록 밖의 활성 pool/server 줄을 주석 처리하고, 끝에 블록을 붙인다. 멱등."""
    lines = _strip_block(text.splitlines())
    if role != "server":
        lines = ["#" + l if re.match(r"\s*(pool|server)\s", l) else l for l in lines]
    while lines and not lines[-1].strip():
        lines.pop()
    lines += [BLOCK_BEGIN] + block_lines(role, server) + [BLOCK_END]
    return "\n".join(lines) + "\n"


def conf_ok(text: str, role: str, server: str = "") -> bool:
    return render_conf(text, role, server) == text


# ---- 판정 ----

def fmt_ms(x) -> str:
    return "-" if x is None else f"{x:+.1f} ms"


def judge_sync(tracking: dict, sources: list):
    """('ok'|'warn'|'bad', 설명). ok = Leap Normal, 따르는 서버(^*) 있음, |Last offset| < OFFSET_OK_MS."""
    if not tracking:
        return "bad", "chronyc 응답 없음"
    if not sources:
        return "bad", "서버 줄 없음 (chrony 설정 전)"
    selected = [s for s in sources if s["state"] == "*"]
    if not selected:
        return "warn", "아직 서버를 고르지 못함: " + ", ".join(f"{s['name']} reach {s['reach']}" for s in sources)
    if tracking.get("leap") != "Normal":
        return "warn", f"Leap {tracking.get('leap')}"
    off = tracking.get("last_offset_ms")
    if off is None or abs(off) >= OFFSET_OK_MS:
        return "warn", f"오프셋 {fmt_ms(off)} (기준 {OFFSET_OK_MS:g} ms 안)"
    return "ok", f"{selected[0]['name']} 오프셋 {fmt_ms(off)}, reach {selected[0]['reach']}"


# ---- 실행기와 설정 ----

@dataclass
class Result:
    rc: int
    out: str


def mask(cmd: list) -> str:
    """로그용 명령 문자열. `password` 다음 인자는 ***."""
    parts, hide = [], False
    for a in cmd:
        parts.append("***" if hide else shlex.quote(a))
        hide = a == "password"
    return " ".join(parts)


class Runner:
    """명령 실행기. sudo는 세션 비밀번호로 `sudo -S -v` 뒤 `sudo -n`. dry-run이면 명령만 로그에 남긴다."""

    def __init__(self, dry_run: bool = False, log=None):
        self.dry_run = dry_run
        self.log = log or (lambda s: None)
        self.password = None          # 메모리에만. 파일·로그에 쓰지 않는다.

    def set_password(self, pw: str) -> bool:
        if self.dry_run:
            self.password = pw
            return True
        ok = self._exec(["sudo", "-S", "-k", "-v", "-p", ""], input=pw + "\n", timeout=15).rc == 0
        self.password = pw if ok else None
        return ok

    def run(self, cmd: list, sudo: bool = False, input=None, timeout: int = 60, quiet: bool = False) -> Result:
        shown = ("sudo " if sudo else "") + mask(cmd)
        log = (lambda s: None) if quiet else self.log
        if self.dry_run:
            log("$ " + shown + (f"  (stdin {len(input)} bytes)" if input else ""))
            return Result(0, "")
        log("$ " + shown)
        if sudo:
            if self.password is None:
                return Result(1, "sudo 비밀번호가 없다")
            v = self._exec(["sudo", "-S", "-v", "-p", ""], input=self.password + "\n", timeout=15)
            if v.rc != 0:
                self.password = None        # 틀린 비밀번호로 계속 두드리지 않는다. 창이 다시 묻는다.
                return Result(v.rc, "sudo 인증 실패: " + v.out.strip())
            cmd = ["sudo", "-n"] + list(cmd)
        r = self._exec(cmd, input=input, timeout=timeout)
        for line in r.out.strip().splitlines()[-5:]:
            log("  " + line)
        return r

    @staticmethod
    def _exec(cmd: list, input=None, timeout: int = 60) -> Result:
        try:
            p = subprocess.run(cmd, input=input, stdin=None if input is not None else subprocess.DEVNULL,
                               capture_output=True, text=True, timeout=timeout)
            return Result(p.returncode, p.stdout + p.stderr)
        except FileNotFoundError:
            return Result(127, f"실행 파일 없음: {cmd[0]}")
        except subprocess.TimeoutExpired:
            return Result(124, f"시간 초과 {timeout}s: {cmd[0]}")
        except OSError as e:
            return Result(126, f"실행 실패: {e}")


def write_root_file(runner: Runner, path: str, text: str, secret: bool = False) -> Result:
    """root 소유 파일 쓰기. secret이면 0600으로 만들고 내용이 stdout으로 되풀이되지 않게 한다(tee는 되풀이한다)."""
    if secret:
        return runner.run(["sh", "-c", 'umask 077; cat > "$1"', "sh", path], sudo=True, input=text)
    return runner.run(["tee", path], sudo=True, input=text)


CONFIG_PATH = Path.home() / ".config" / "gtgui.json"


@dataclass
class Settings:
    role: str = ""
    tether_iface: str = ""                    # 테더용 이더넷 이름. 비워 두면 설정에서 고르라고 한다(라이다 동글과 겹치지 않게).
    server_override: str = ""                 # 고른 서버. 비면 역할 기본값(수상: 한 대만 보이면 그것, 수중: 10.10.0.1)

    @classmethod
    def load(cls, path=CONFIG_PATH) -> "Settings":
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        if not isinstance(data, dict):
            return cls()
        s = cls()
        if data.get("role") in ROLES:
            s.role = data["role"]
        for k in ("tether_iface", "server_override"):
            if isinstance(data.get(k), str):
                setattr(s, k, data[k])
        return s

    def save(self, path=CONFIG_PATH) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")


# ---- 시스템 질의 (읽기 전용, 테스트에서 가짜로 바꾼다) ----

class System:
    def which(self, name: str):
        return shutil.which(name)

    def read(self, path: str):
        try:
            return Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    def hostname(self) -> str:
        return socket.gethostname()

    def run(self, cmd: list, timeout: int = 10) -> Result:
        return Runner._exec(cmd, timeout=timeout)


def _last_line(r: Result) -> str:
    lines = r.out.strip().splitlines()
    return lines[-1] if lines else ""


# ---- 역할별 단계 ----

PACKAGES = {
    "server": ["chrony", "avahi-daemon", "libnss-mdns", "avahi-utils"],
    "surface": ["chrony", "avahi-daemon", "libnss-mdns", "avahi-utils"],
    "underwater": ["chrony"],
}


@dataclass
class Step:
    key: str
    title: str
    check: Callable                      # () -> ("ok"|"bad"|"na", 설명). 시스템을 바꾸지 않는다.
    apply: Optional[Callable] = None     # (params: dict) -> (성공, 설명). None이면 재검사가 곧 실행.
    sudo: bool = False
    poll: bool = False                   # 5초마다 다시 검사
    inputs: tuple = ()                   # 실행 전에 창에서 받을 값 이름


def server_choices(system: System) -> list:
    """avahi로 `_ntp._udp`를 공개한 서버들, '<chrony에 적을 것>  (<다른 표기>)' 꼴. 첫 낱말이 서버 주소가 된다.
    이 기계와 호스트명이 같은 서버는 주소를 앞에 둔다: 그 .local 이름은 켜지는 순서에 따라 이 기계를 가리킬 수 있다."""
    if not system.which("avahi-browse"):
        return []
    own = system.hostname() + ".local"
    found = parse_avahi_browse(system.run(["avahi-browse", "-rtp", "_ntp._udp"], timeout=8).out)
    return [f"{f['addr']}  ({f['host']})" if f["host"] == own else f"{f['host']}  ({f['addr']})" for f in found]


def server_address(role: str, settings: Settings, system: System) -> str:
    if settings.server_override.strip():
        return settings.server_override.strip()
    if role == "underwater":
        return TETHER_SERVER
    if role == "surface":
        found = server_choices(system)
        return found[0].split()[0] if len(found) == 1 else ""     # 여러 대면 대신 고르지 않는다: 응답 순서는 매번 다르다
    return ""


def wifi_list(system: System) -> list:
    return parse_nmcli_wifi_list(system.run(["nmcli", "-t", "-f", "SSID,SIGNAL", "dev", "wifi", "list", "--rescan", "yes"], timeout=20).out)


def sync_status(system: System, role: str = ""):
    """(ok|warn|bad, 설명, tracking dict). 서버는 자기 시계가 Normal이면 ok."""
    if not system.which("chronyc"):
        return "bad", "chronyc 없음", {}
    t = parse_tracking(system.run(["chronyc", "tracking"], timeout=5).out)
    if role == "server":
        if not t:
            return "bad", "chronyc 응답 없음", t
        if t.get("leap") != "Normal":
            return "warn", f"Leap {t.get('leap')}", t
        return "ok", f"기준 시계 제공 중 (stratum {t.get('stratum')}, 오프셋 {fmt_ms(t.get('last_offset_ms'))})", t
    s = parse_sources(system.run(["chronyc", "sources"], timeout=5).out)
    st, detail = judge_sync(t, s)
    return st, detail, t


LOOPBACK = ("127.0.0.1", "::1", "localhost")
STALE_S = 60


def client_table(system: System, clients_text: str, names: Optional[dict] = None) -> list:
    """서버용 로봇 표. clients_text는 `sudo chronyc -n clients` 출력. 줄마다 `chronyc -h <주소> tracking`을 읽는다.

    PC 자신(루프백, NTP 요청 0)은 뺀다. 오래된 줄(마지막 요청 STALE_S 초 넘음)은 묻지 않고 stale로 둔다.
    도달 불가 주소에 chronyc가 7초를 쓰므로 timeout 500 ms·retries 1로 줄인다."""
    rows = []
    for c in parse_clients(clients_text):
        if c["host"] in LOOPBACK or not c["ntp"]:
            continue
        if c["last"] is not None and c["last"] > STALE_S:
            t, status = {}, "stale"
        else:
            t = parse_tracking(system.run(["chronyc", "-h", c["host"], "-m", "timeout 500", "retries 1", "tracking"], timeout=3).out)
            off = t.get("last_offset_ms") if t else None
            if not t:
                status = "bad"
            elif t.get("leap") == "Normal" and off is not None and abs(off) < OFFSET_OK_MS:
                status = "ok"
            else:
                status = "warn"
        rows.append({"host": c["host"], "name": (names or {}).get(c["host"], ""), "last": c["last"],
                     "offset_ms": t.get("last_offset_ms") if t else None, "leap": t.get("leap") if t else None, "status": status})
    return rows


def resolve_name(system: System, addr: str) -> str:
    """`avahi-resolve-address` 의 '<주소>\\t<이름>' 줄만 믿는다. 실패 문장은 빈 문자열."""
    if not system.which("avahi-resolve-address"):
        return ""
    for line in system.run(["avahi-resolve-address", addr], timeout=3).out.splitlines():
        parts = line.split("\t")
        if len(parts) == 2 and parts[0].strip() == addr:
            return parts[1].strip()
    return ""


def steps_to_run(steps: list, status: dict) -> list:
    """[전부 맞추기]가 실행할 단계: 실행이 있고 검사 결과가 bad인 것만. 검사 전(상태 없음)은 건너뛴다."""
    return [s for s in steps if s.apply is not None and status.get(s.key, ("", ""))[0] == "bad"]


def _safe(check):
    def wrapped():
        try:
            return check()
        except Exception as e:       # 검사 하나의 예외가 체크리스트 전체를 비우지 않게
            return "bad", f"검사 오류: {e!r}"
    return wrapped


NM_CONN_DIR = "/etc/NetworkManager/system-connections"


def wifi_keyfile(ssid: str, password: str) -> str:
    """NetworkManager 키파일. 비밀번호가 명령줄·로그에 안 나오게 파일로 넣는다. 자동 연결이라 재부팅 뒤 스스로 붙는다."""
    text = f"[connection]\nid={ssid}\ntype=wifi\nautoconnect=true\n\n[wifi]\nssid={ssid}\nmode=infrastructure\n\n"
    if password:
        text += f"[wifi-security]\nkey-mgmt=wpa-psk\npsk={password}\n\n"
    return text + "[ipv4]\nmethod=auto\n\n[ipv6]\nmethod=auto\n"


def profiles_on_iface(system: System, iface: str) -> list:
    """같은 인터페이스에 묶인 다른 NetworkManager 프로파일 이름(tether 제외)."""
    names = [n for n in system.run(["nmcli", "-g", "NAME", "con", "show"]).out.splitlines() if n and n != "tether"]
    return [n for n in names if system.run(["nmcli", "-g", "connection.interface-name", "con", "show", n]).out.strip() == iface]


def steps_for_role(role: str, settings: Settings, runner: Runner, system: System) -> list:
    pk = PACKAGES[role]

    def packages_check():
        missing = [p for p in pk if system.run(["dpkg", "-s", p]).rc != 0]
        return ("ok", "설치됨: " + ", ".join(pk)) if not missing else ("bad", "설치 필요: " + ", ".join(missing))

    def packages_apply(params):
        missing = [p for p in pk if system.run(["dpkg", "-s", p]).rc != 0]
        if not missing:
            return True, "이미 설치됨"
        r = runner.run(["apt-get", "update"], sudo=True, timeout=300)
        if r.rc != 0:
            return False, "apt-get update 실패 (인터넷 되는 망인가?): " + _last_line(r)
        r = runner.run(["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "-o", "DPkg::Lock::Timeout=120", "install", "-y"] + missing,
                       sudo=True, timeout=900)
        return r.rc == 0, _last_line(r)

    def wifi_check():
        if not system.which("nmcli"):
            return "na", "NetworkManager(nmcli) 없음 — 이 기계는 손으로 연결"
        devs = [d for d in parse_nmcli_devices(system.run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device"]).out) if d["type"] == "wifi"]
        if not devs:
            return "na", "Wi-Fi 장치 없음"
        on = [d for d in devs if d["state"] == "connected"]
        return ("ok", f"{on[0]['connection']} ({on[0]['device']})") if on else ("bad", "Wi-Fi 연결 안 됨")

    def wifi_apply(params):
        # 비밀번호는 키파일(root 0600)로만 간다. 명령줄 인자로 주면 ps와 sudo 로그(auth.log)에 남는다.
        ssid = params["ssid"]
        path = f"{NM_CONN_DIR}/{ssid.replace('/', '_')}.nmconnection"
        runner.run(["nmcli", "con", "delete", "id", ssid], sudo=True, quiet=True)     # 같은 이름의 옛 프로파일. 없으면 실패해도 그만
        r = write_root_file(runner, path, wifi_keyfile(ssid, params.get("password", "")), secret=True)
        if r.rc != 0:
            return False, _last_line(r)
        r = runner.run(["nmcli", "con", "reload"], sudo=True)
        if r.rc != 0:
            return False, _last_line(r)
        r = runner.run(["nmcli", "-w", "45", "con", "up", "id", ssid], sudo=True, timeout=60)
        return r.rc == 0, _last_line(r)

    ip = TETHER_IP.get(role, "")

    def tether_profile():
        """(설정된 IP 목록 줄, 인터페이스) — `tether` 프로파일이 없으면 None."""
        r = system.run(["nmcli", "-g", "ipv4.addresses,connection.interface-name", "con", "show", "tether"])
        if r.rc != 0:
            return None
        lines = r.out.splitlines()
        return (lines[0].strip() if lines else "", lines[1].strip() if len(lines) > 1 else "")

    def tether_check():
        # "설정됨"은 프로파일 기준이다. 케이블이 없으면 IP가 안 붙어도 설정은 된 것이다(수중로봇이 없는 날도 초록).
        if not system.which("nmcli"):
            return "na", "NetworkManager(nmcli) 없음 — 테더 IP는 손으로"
        iface = settings.tether_iface.strip()
        if not iface:
            return "bad", "테더 이더넷 인터페이스를 메뉴 설정에서 지정 (`ip link`로 확인. 라이다 동글과 다른 것)"
        prof = tether_profile()
        if prof is None or ip + "/" not in prof[0] or prof[1] != iface:
            return "bad", f"{iface}에 {ip}/24 프로파일 없음"
        up = f" {ip}/" in system.run(["ip", "-4", "-o", "addr", "show", "dev", iface]).out
        return "ok", f"{iface} {ip}/24 설정됨, " + ("케이블 연결됨" if up else "케이블 없음 (꽂으면 자동)")

    def tether_apply(params):
        iface = settings.tether_iface.strip()
        if not iface:
            return False, "테더 인터페이스 미지정"
        others = profiles_on_iface(system, iface)
        if others:
            return False, f"{iface}는 다른 프로파일({', '.join(others)})이 쓴다. 다른 동글을 테더에 쓰거나 메뉴 설정에서 인터페이스를 바꾸기"
        props = ["ipv4.method", "manual", "ipv4.addresses", ip + "/24", "connection.autoconnect", "yes"]
        if tether_profile() is not None:
            r = runner.run(["nmcli", "con", "modify", "tether", "connection.interface-name", iface] + props, sudo=True)
        else:
            r = runner.run(["nmcli", "con", "add", "type", "ethernet", "ifname", iface, "con-name", "tether"] + props, sudo=True)
        if r.rc != 0:
            return False, _last_line(r)
        up = runner.run(["nmcli", "-w", "10", "con", "up", "tether"], sudo=True, timeout=30)
        return True, "프로파일 저장됨" + ("" if up.rc == 0 else ". 지금은 못 올림(케이블 없음?) — 꽂으면 자동으로 붙는다")

    def discover_check():
        addr = server_address(role, settings, system)
        if not addr and not system.which("avahi-browse"):
            return "bad", "avahi-browse 없음 — 패키지 설치 단계를 먼저 실행 (avahi-utils)"
        if not addr:
            n = len(server_choices(system))
            if n:
                return "bad", f"서버가 {n}대 보임 — [실행]에서 고르기"
            return "bad", "서버가 안 보임 (avahi). 서버 PC가 켜져 같은 망에 있는지, 아니면 [실행]에서 주소를 직접 적기"
        r = system.run(["ping", "-c1", "-W1", addr], timeout=5)
        if r.rc != 0:
            return "bad", f"{addr} 응답 없음"
        return "ok", addr + ("" if settings.server_override.strip() else " (한 대만 보여 자동)")

    def discover_apply(params):
        settings.server_override = params["server"].strip()     # 창이 설정 파일에 남긴다
        return True, f"서버 {settings.server_override}"

    def chrony_check():
        text = system.read(CHRONY_CONF)
        if text is None:
            return "bad", f"{CHRONY_CONF} 없음 (chrony 미설치?)"
        addr = "" if role == "server" else server_address(role, settings, system)
        if role != "server" and not addr:
            return "bad", "서버 주소 없음 (앞 단계)"
        if not conf_ok(text, role, addr):
            return "bad", "설정 파일이 역할과 다름" + ("" if role == "server" else f" (서버 {addr})")
        if role == "server" and system.read(AVAHI_SERVICE) is None:
            return "bad", "avahi 서비스 파일 없음 (로봇이 서버를 못 찾는다)"
        act = system.run(["systemctl", "is-active", "chrony"]).out.strip()
        return ("ok", f"설정됨, 서비스 {act}") if act == "active" else ("bad", f"설정됨, 서비스 {act or '꺼짐'}")

    def chrony_apply(params):
        text = system.read(CHRONY_CONF)
        if text is None:
            return False, f"{CHRONY_CONF} 없음"
        addr = "" if role == "server" else server_address(role, settings, system)
        if role != "server" and not addr:
            return False, "서버 주소 없음"
        r = write_root_file(runner, CHRONY_CONF, render_conf(text, role, addr))
        if r.rc != 0:
            return False, _last_line(r)
        r = runner.run(["systemctl", "restart", "chrony"], sudo=True, timeout=30)    # 쓴 직후 재시작. 뒤 단계가 실패해도 설정은 산다
        if r.rc != 0:
            return False, _last_line(r)
        if role == "server":
            r = write_root_file(runner, AVAHI_SERVICE, AVAHI_SERVICE_XML)
            if r.rc != 0:
                return False, _last_line(r)
            if system.which("ufw"):
                # 상태 문자열은 로캘에 따라 번역돼("상태: 활성") 비교가 안 된다. 켜져 있든 꺼져 있든 규칙 추가는 멱등이라 그냥 넣는다.
                runner.run(["ufw", "allow", "123/udp"], sudo=True)
        return True, "설정 적용, chrony 재시작"

    def sync_check():
        st, detail, _t = sync_status(system, role)
        return ("ok" if st == "ok" else "bad"), detail

    steps = [Step("packages", "패키지 설치", _safe(packages_check), packages_apply, sudo=True)]
    if role in ("server", "surface"):
        steps.append(Step("wifi", "Wi-Fi 연결", _safe(wifi_check), wifi_apply, sudo=True, inputs=("ssid", "password")))
    if role in ("server", "underwater"):
        steps.append(Step("tether", f"테더 IP {ip}", _safe(tether_check), tether_apply, sudo=True))
    if role == "surface":
        steps.append(Step("discover", "서버 고르기", _safe(discover_check), discover_apply, inputs=("server",)))
    steps.append(Step("chrony", "chrony 설정", _safe(chrony_check), chrony_apply, sudo=True))
    steps.append(Step("sync", "동기 상태", _safe(sync_check), None, poll=True))
    return steps
