# -*- coding: utf-8 -*-
"""keep-scale-bridge：一个页面看全部 —— BLE 体重秤监听 + 体成分 + Garmin 同步。

一条命令启动，浏览器打开 http://127.0.0.1:8787 即可。

后端做三件事（都在一个进程里）：
  1. 后台线程跑 BLE 监听（bleak），收到「测量完成」帧就解码 + 算体成分
  2. 结果落 CSV、进内存，按需写 Garmin
  3. 提供 JSON 接口给前端轮询

环境变量：
  PORT=8787  HEIGHT_CM=170  AGE=30  SEX=1
  SCALE_MAC=<秤的蓝牙地址>       # 必填，见 README
  GARMIN_TOKEN_DIR=./data/tokens # 留空 = 不写 Garmin
  AUTO_SYNC=1                    # 1=每次称完自动写 Garmin
  DATA_DIR=./data
"""
import asyncio
import csv
import json
import os
import struct
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
SO = os.path.join(HERE, "lib", "libbhBodyComposition.so")
DATA = os.environ.get("DATA_DIR", os.path.join(HERE, "data"))
SETTINGS = os.path.join(DATA, "settings.json")
CSV_PATH = os.path.join(DATA, "bodycomp_log.csv")

SCALE_MAC = os.environ.get("SCALE_MAC", "").strip()
CH_NOTIFY = "0000ff01-0000-1000-8000-00805f9b34fb"

STACK_TOP, STACK_SIZE = 0x300000, 0x20000
STRUCT, OUT, RET_MAGIC, FN = 0x100000, 0x101000, 0x400000, 0x8D4

OUT_FIELDS = {
    "fat_kg": 0x00, "fat_pct": 0x02, "bmi": 0x0C, "bmr": 0x12, "body_age": 0x16,
    "ffm_kg": 0x18, "subcut_fat_kg": 0x1A, "subcut_fat_pct": 0x1C, "ideal_kg": 0x28,
    "water_pct": 0x2A, "visceral_fat": 0x32, "skeletal_muscle_kg": 0x34,
    "protein_pct": 0x3A, "muscle_rate_pct": 0x3E, "muscle_kg": 0x40,
}
INT_FIELDS = {"bmr", "body_age", "visceral_fat"}
COLUMNS = ["time", "weight_kg", "z50_ohm", "z100_ohm"] + list(OUT_FIELDS) + ["error", "synced"]

DEFAULTS = {
    "height_cm": int(os.environ.get("HEIGHT_CM", 170)),
    "age": int(os.environ.get("AGE", 30)),
    "sex": int(os.environ.get("SEX", 1)),
    "auto_sync": os.environ.get("AUTO_SYNC", "1") == "1",
    "garmin_token_dir": os.environ.get("GARMIN_TOKEN_DIR", os.path.join(DATA, "tokens")),
}

STATE = {
    "settings": dict(DEFAULTS),
    "rows": [],
    "ble": "starting",      # starting | scanning | connected | error
    "ble_detail": "",
    "garmin": "unknown",    # unknown | ok | error | disabled
    "garmin_detail": "",
    "listening": True,
    "started": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    "injected": 0,
}
LOCK = threading.Lock()


# ---------------------------------------------------------------- 算法

def le24(b):
    return b[0] | (b[1] << 8) | (b[2] << 16)


def decode_impedance(v):
    num = ((v & 0xF00) | ((v >> 16) & 0xFF)) - ((v & 0xFF) << 2) - ((v >> 12) & 0xF)
    return (num + (1 if num < 0 else 0)) // 2


class BodyComp:
    def __init__(self):
        from elftools.elf.elffile import ELFFile
        from unicorn import UC_ARCH_ARM64, UC_HOOK_CODE, UC_MODE_ARM, Uc

        self.uc = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        with open(SO, "rb") as f:
            elf = ELFFile(f)
            for seg in elf.iter_segments():
                if seg["p_type"] != "PT_LOAD":
                    continue
                start = seg["p_vaddr"] & ~0xFFF
                end = (seg["p_vaddr"] + seg["p_memsz"] + 0xFFF) & ~0xFFF
                self.uc.mem_map(start, end - start, 7)
                self.uc.mem_write(seg["p_vaddr"], seg.data())
        self.uc.mem_map(STACK_TOP - STACK_SIZE, STACK_SIZE, 7)
        self.uc.mem_map(STRUCT, 0x2000, 7)
        self.uc.mem_map(RET_MAGIC & ~0xFFF, 0x2000, 7)
        self.uc.hook_add(UC_HOOK_CODE, self._hook)

    def _hook(self, uc, address, size, _u):
        if RET_MAGIC <= address < RET_MAGIC + 0x2000:
            uc.emu_stop()

    def compute(self, e50, e100, weight_kg, height_cm, age, sex):
        from unicorn.arm64_const import (
            UC_ARM64_REG_LR, UC_ARM64_REG_SP, UC_ARM64_REG_X0, UC_ARM64_REG_X1,
        )

        uc = self.uc
        buf = bytearray(0x40)
        buf[0], buf[1], buf[2], buf[3] = sex, height_cm, age, 0
        struct.pack_into("<H", buf, 4, int(round(weight_kg * 10)))
        struct.pack_into("<I", buf, 8, e50)
        struct.pack_into("<I", buf, 0xC, e100)
        uc.mem_write(STRUCT, bytes(buf))
        uc.mem_write(OUT, b"\x00" * 0x100)
        uc.reg_write(UC_ARM64_REG_SP, STACK_TOP - 0x1000)
        uc.reg_write(UC_ARM64_REG_LR, RET_MAGIC)
        uc.reg_write(UC_ARM64_REG_X0, STRUCT)
        uc.reg_write(UC_ARM64_REG_X1, OUT)
        uc.emu_start(FN, RET_MAGIC, timeout=20_000_000)
        return bytes(uc.mem_read(OUT, 0x80)), uc.reg_read(UC_ARM64_REG_X0)


_lib = None
_lib_lock = threading.Lock()


def get_lib():
    global _lib
    with _lib_lock:
        if _lib is None:
            _lib = BodyComp()
        return _lib


def process(weight_kg, payload_hex=None, when=None):
    s = STATE["settings"]
    row = {"time": when or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "weight_kg": round(float(weight_kg), 2)}
    if not payload_hex:
        row["error"] = "no_payload"
        return row
    payload = bytes.fromhex(payload_hex)
    if len(payload) != 6:
        row["error"] = "payload_len"
        return row
    e50, e100 = le24(payload[0:3]), le24(payload[3:6])
    row["z50_ohm"] = decode_impedance(e50)
    row["z100_ohm"] = decode_impedance(e100)
    out, err = get_lib().compute(e50, e100, float(weight_kg),
                                 s["height_cm"], s["age"], s["sex"])
    if err:
        lo, hi = 200, 1200
        bad = not (lo <= row["z50_ohm"] <= hi and lo <= row["z100_ohm"] <= hi)
        row["error"] = "impedance_out_of_range" if bad else f"native_reject_{err}"
        return row
    for name, off in OUT_FIELDS.items():
        v = struct.unpack_from("<H", out, off)[0]
        row[name] = v if name in INT_FIELDS else round(v / 10, 1)
    return row


# ---------------------------------------------------------------- 存储 / 同步

def load_settings():
    if os.path.exists(SETTINGS):
        try:
            with open(SETTINGS, encoding="utf-8") as f:
                STATE["settings"].update(json.load(f))
        except Exception:
            pass


def save_settings():
    os.makedirs(DATA, exist_ok=True)
    with open(SETTINGS, "w", encoding="utf-8") as f:
        json.dump(STATE["settings"], f, ensure_ascii=False, indent=2)


def load_rows():
    if not os.path.exists(CSV_PATH):
        return
    with open(CSV_PATH, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            STATE["rows"].append(r)


def rewrite_csv():
    os.makedirs(DATA, exist_ok=True)
    with open(CSV_PATH, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
        w.writeheader()
        for r in STATE["rows"]:
            w.writerow(r)


def append_csv(row):
    os.makedirs(DATA, exist_ok=True)
    new = not os.path.exists(CSV_PATH)
    with open(CSV_PATH, "a", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerow(row)


def _garmin_client():
    td = STATE["settings"].get("garmin_token_dir") or ""
    if not td or not os.path.exists(os.path.join(td, "garmin_tokens.json")):
        raise RuntimeError(f"没有令牌文件：{td}")
    from garminconnect import Garmin

    c = Garmin()
    c.login(td)
    return c


# ---- 界面内登录 -------------------------------------------------------

MFA = {"client": None, "state": None}


def token_info():
    td = STATE["settings"].get("garmin_token_dir") or ""
    p = os.path.join(td, "garmin_tokens.json") if td else ""
    if p and os.path.exists(p):
        st = os.stat(p)
        return {"dir": td, "path": p, "exists": True, "size": st.st_size,
                "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")}
    return {"dir": td, "path": p, "exists": False, "size": 0, "mtime": ""}


def garmin_login(email, password):
    """返回 {status: ok|mfa|error, detail}。凭证只在内存里用于这一次登录。"""
    td = STATE["settings"].get("garmin_token_dir") or ""
    if not td:
        return {"status": "error", "detail": "没有设置令牌目录"}
    os.makedirs(td, exist_ok=True)
    try:
        from garminconnect import Garmin

        c = Garmin()
        status, state = c.client.login(email, password, return_on_mfa=True)
        if status == "needs_mfa":
            MFA["client"], MFA["state"] = c, state
            return {"status": "mfa", "detail": "需要验证码"}
        c._load_profile_and_settings()
        c.client.dump(td)
        STATE["garmin"], STATE["garmin_detail"] = "ok", "令牌已更新"
        return {"status": "ok", "detail": f"登录成功：{_display_name(c)}"}
    except Exception as e:
        return {"status": "error", "detail": f"{type(e).__name__}: {e}"}


def garmin_mfa(code):
    c, state = MFA.get("client"), MFA.get("state")
    if not c or state is None:
        return {"status": "error", "detail": "没有待完成的 MFA 登录，请重新点登录"}
    td = STATE["settings"].get("garmin_token_dir") or ""
    try:
        c.resume_login(state, code)
        MFA["client"], MFA["state"] = None, None
        c.client.dump(td)
        STATE["garmin"], STATE["garmin_detail"] = "ok", "令牌已更新"
        return {"status": "ok", "detail": f"登录成功：{_display_name(c)}"}
    except Exception as e:
        return {"status": "error", "detail": f"{type(e).__name__}: {e}"}


def _display_name(c):
    try:
        return c.get_full_name()
    except Exception:
        return "(已登录)"


def push_row(row):
    try:
        c = _garmin_client()
        c.add_body_composition(
            timestamp=row["time"].replace(" ", "T"),
            weight=float(row["weight_kg"]),
            percent_fat=float(row["fat_pct"]) if row.get("fat_pct") else None,
            percent_hydration=float(row["water_pct"]) if row.get("water_pct") else None,
            muscle_mass=float(row["skeletal_muscle_kg"]) if row.get("skeletal_muscle_kg") else None,
            bmi=float(row["bmi"]) if row.get("bmi") else None,
            basal_met=int(float(row["bmr"])) if row.get("bmr") else None,
            # metabolic_age 不发：Garmin 会渲染成 1.19e12 这种乱码
        )
        row["synced"] = "1"
        STATE["garmin"] = "ok"
        STATE["garmin_detail"] = f"已写入 {row['time']}"
        return True
    except Exception as e:
        STATE["garmin"] = "error"
        STATE["garmin_detail"] = f"{type(e).__name__}: {e}"
        return False


def sync_pending(limit=20):
    done = 0
    with LOCK:
        for r in STATE["rows"]:
            if r.get("synced") == "1" or r.get("error"):
                continue
            if push_row(r):
                done += 1
            else:
                break
            if done >= limit:
                break
        if done:
            rewrite_csv()
    return done


def build_manual(weight_kg, when_str, payload_hex=None):
    """手动补录：没有载荷就只记体重，绝不编体成分。"""
    row = process(weight_kg, payload_hex or None, when_str)
    row["manual"] = "1"
    return row


def accept_row(row):
    with LOCK:
        STATE["rows"].append(row)
        append_csv(row)
        STATE["garmin"] = STATE["garmin"]
    if STATE["settings"].get("auto_sync") and not row.get("error"):
        threading.Thread(target=lambda: (push_row(row), rewrite_csv()), daemon=True).start()


# ---------------------------------------------------------------- BLE 线程

def ble_thread():
    import logging
    logging.getLogger("bleak").setLevel(logging.ERROR)

    async def run():
        from bleak import BleakClient, BleakScanner

        seen = asyncio.Event()

        def on_advert(dev, _adv):
            if SCALE_MAC and (dev.address or "").lower() == SCALE_MAC.lower():
                seen.set()

        def on_notify(_sender, data: bytearray):
            b = bytes(data)
            if len(b) < 13 or b[0] != 0x03 or b[1] != 0x53 or b[2] != 0x56:
                return
            tail = b[11:]
            if tail[-2:] != b"\x00\x01":
                return
            weight = struct.unpack_from(">H", b, 9)[0] / 200.0
            row = process(weight, tail[:6].hex())
            accept_row(row)

        scanner = BleakScanner(detection_callback=on_advert)
        await scanner.start()
        STATE["ble"] = "scanning"
        STATE["ble_detail"] = "等待上秤唤醒"
        while STATE["listening"]:
            try:
                await asyncio.wait_for(seen.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                continue
            seen.clear()
            try:
                async with BleakClient(SCALE_MAC, timeout=8.0) as cli:
                    STATE["ble"] = "connected"
                    STATE["ble_detail"] = "已连接，等待测量完成"
                    await cli.start_notify(CH_NOTIFY, on_notify)
                    while cli.is_connected and STATE["listening"]:
                        await asyncio.sleep(1)
                    STATE["ble"] = "scanning"
                    STATE["ble_detail"] = "连接断开，重新扫描"
            except Exception as e:
                STATE["ble"] = "error"
                STATE["ble_detail"] = f"{type(e).__name__}: {e}"
                await asyncio.sleep(2)
        await scanner.stop()

    asyncio.run(run())


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "scale-ui/1.0"

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        p = self.path.split("?")[0]
        if p in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
        elif p == "/api/state":
            with LOCK:
                pending = sum(1 for r in STATE["rows"] if r.get("synced") != "1" and not r.get("error"))
                body = {
                    "settings": STATE["settings"],
                    "ble": STATE["ble"],
                    "ble_detail": STATE["ble_detail"],
                    "garmin": STATE["garmin"],
                    "garmin_detail": STATE["garmin_detail"],
                    "started": STATE["started"],
                    "pending": pending,
                    "token": token_info(),
                    "rows": list(reversed(STATE["rows"][-50:])),
                }
            self._send(200, json.dumps(body, ensure_ascii=False))
        elif p == "/api/export":
            if os.path.exists(CSV_PATH):
                with open(CSV_PATH, "rb") as f:
                    self._send(200, f.read(), "text/csv; charset=utf-8")
            else:
                self._send(404, "no data")
        else:
            self._send(404, "{}")

    def do_POST(self):
        p = self.path.split("?")[0]
        n = int(self.headers.get("Content-Length", "0"))
        try:
            data = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            data = {}

        if p == "/api/inject":            # 手动注入一条（自测用）
            row = process(data.get("weight_kg", 70.0), data.get("payload_hex"),
                          data.get("time"))
            accept_row(row)
            self._send(200, json.dumps({"row": row}, ensure_ascii=False))
        elif p == "/api/sync":
            done = sync_pending()
            self._send(200, json.dumps({"synced": done, "detail": STATE["garmin_detail"]},
                                       ensure_ascii=False))
        elif p == "/api/manual":
            w = data.get("weight_kg")
            if w in (None, ""):
                self._send(400, json.dumps({"error": "weight_kg required"}, ensure_ascii=False))
                return
            row = build_manual(w, data.get("time") or None, data.get("payload_hex") or None)
            accept_row(row)
            self._send(200, json.dumps({"row": row}, ensure_ascii=False))
        elif p == "/api/garmin/login":
            email = str(data.get("email") or "").strip()
            password = str(data.get("password") or "")
            if not email or not password:
                self._send(400, json.dumps({"status": "error", "detail": "邮箱和密码都要填"},
                                           ensure_ascii=False))
                return
            res = garmin_login(email, password)      # 可能耗时十几秒
            self._send(200, json.dumps(res, ensure_ascii=False))
        elif p == "/api/garmin/mfa":
            res = garmin_mfa(str(data.get("code") or "").strip())
            self._send(200, json.dumps(res, ensure_ascii=False))
        elif p == "/api/profile":
            with LOCK:
                for k in ("height_cm", "age", "sex"):
                    if k in data:
                        STATE["settings"][k] = int(data[k])
                if "auto_sync" in data:
                    STATE["settings"]["auto_sync"] = bool(data["auto_sync"])
                if "garmin_token_dir" in data:
                    STATE["settings"]["garmin_token_dir"] = str(data["garmin_token_dir"])
                save_settings()
            self._send(200, json.dumps(STATE["settings"], ensure_ascii=False))
        elif p == "/api/delete":          # 从清单里删一条（不动 Garmin）
            key = data.get("time")
            with LOCK:
                STATE["rows"] = [r for r in STATE["rows"] if r.get("time") != key]
                rewrite_csv()
            self._send(200, "{}")
        else:
            self._send(404, "{}")


def garmin_probe():
    """启动时用已存令牌做一次轻量验证，让顶部状态灯反映真实情况。"""
    try:
        c = _garmin_client()
        name = c.get_full_name()
        STATE["garmin"] = "ok"
        STATE["garmin_detail"] = f"已登录：{name}"
    except Exception as e:
        STATE["garmin"] = "error"
        STATE["garmin_detail"] = f"{type(e).__name__}: {e}"


def main():
    os.makedirs(DATA, exist_ok=True)
    load_settings()
    load_rows()
    if SCALE_MAC:
        threading.Thread(target=ble_thread, daemon=True).start()
    else:
        print("[!] SCALE_MAC 未设置：蓝牙监听不会启动（见 README 第 3 步）", flush=True)
    threading.Thread(target=garmin_probe, daemon=True).start()
    port = int(os.environ.get("PORT", 8787))
    print(f"scale-ui on http://127.0.0.1:{port}  data={DATA}  "
          f"garmin_token_dir={STATE['settings'].get('garmin_token_dir')}", flush=True)
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    if os.environ.get("OPEN_BROWSER", "1") == "1":
        # 端口已经绑上了再开浏览器，避免打开时还没监听导致 ERR_CONNECTION_REFUSED
        import webbrowser
        threading.Timer(0.6, lambda: webbrowser.open(f"http://127.0.0.1:{port}")).start()
    srv.serve_forever()


if __name__ == "__main__":
    main()


