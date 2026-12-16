"""同步資推組平板，選用主動清查。雲端明文僅寫入暫存目錄。"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

UTC = dt.timezone.utc
HISTORY_MAX = 240          # 每台紀錄的保險上限
HISTORY_FULL_HOURS = 48    # 最近這段時間的紀錄全部保留（判斷規則只看這段）
HISTORY_BUCKET_HOURS = 3   # 更舊的紀錄每幾小時留一筆
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_config(path=None):
    """讀 config.json（學校名稱、分車、門檻），並設定下面會用到的全域值。"""
    global CFG, TPE, LOW, CRITICAL, NIGHT_FULL, STALE_HOURS, HISTORY_DAYS, NIGHT_START, NIGHT_END, CARTS, OTHER
    CFG = json.load(open(path or os.path.join(ROOT, "config.json"), encoding="utf-8"))
    th = CFG.get("thresholds", {})
    LOW = th.get("low", 50)                  # 低於這個百分比 → 需要追蹤
    CRITICAL = th.get("critical", 20)        # 低於這個百分比 → 危險
    NIGHT_FULL = th.get("nightFull", 80)     # 半夜還在充電車裡，電量應該要超過這個值
    STALE_HOURS = th.get("staleHours", 72)   # 超過這麼久沒回報 → 失聯
    HISTORY_DAYS = CFG.get("historyDays", 14)
    TPE = dt.timezone(dt.timedelta(hours=CFG.get("utcOffsetHours", 8)))  # 學校所在時區
    hm = lambda s: tuple(int(x) for x in s.split(":"))
    NIGHT_START = hm(CFG.get("night", {}).get("start", "00:00"))
    NIGHT_END = hm(CFG.get("night", {}).get("end", "07:30"))
    # 依 Jamf 使用者名稱（或裝置名稱）裡的代號分車
    CARTS = [(c["prefix"].upper(), c["label"], c.get("kind", "student")) for c in CFG.get("carts", [])]
    OTHER = CFG.get("otherLabel", "其他")
    return CFG


def log(*a):
    print(*a, file=sys.stderr, flush=True)


class Jamf:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self.token = None
        self.kind = None

    def _req(self, method, path, headers=None, data=None, timeout=60, raw=False):
        r = urllib.request.Request(self.base + path, method=method, headers=headers or {}, data=data)
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            body = resp.read()
            if raw:
                return body
            return json.loads(body) if body else None

    def login(self, use_client=True):
        cid, secret = os.environ.get("JAMF_CLIENT_ID"), os.environ.get("JAMF_CLIENT_SECRET")
        if use_client and cid and secret:
            data = urllib.parse.urlencode({"client_id": cid, "client_secret": secret,
                                           "grant_type": "client_credentials"}).encode()
            res = self._req("POST", "/api/oauth/token",
                            {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}, data)
            self.token, self.kind = res["access_token"], "oauth"
            log("以 API 用戶端登入 Jamf")
        else:
            user, pw = os.environ["JAMF_USER"], os.environ["JAMF_PASSWORD"]
            basic = base64.b64encode(f"{user}:{pw}".encode()).decode()
            res = self._req("POST", "/api/v1/auth/token", {"Authorization": "Basic " + basic, "Accept": "application/json"})
            self.token, self.kind = res["token"], "basic"
            log("以帳號密碼登入 Jamf")

    def login_and_fetch(self):
        """先用 API 用戶端；登入或讀取失敗、而且還有帳號密碼時，自動改用帳號密碼（切換期間不中斷）。"""
        try:
            self.login()
            return self.mobile_devices()
        except urllib.error.HTTPError as e:
            tried_client = os.environ.get("JAMF_CLIENT_ID") and os.environ.get("JAMF_CLIENT_SECRET")
            if not tried_client or self.kind == "basic" or not (os.environ.get("JAMF_USER") and os.environ.get("JAMF_PASSWORD")):
                raise
            log("API 用戶端無法讀取平板資料：HTTP", e.code, "，改用帳號密碼")
            self.token = None
            self.login(use_client=False)
            return self.mobile_devices()

    def get(self, path):
        return self._req("GET", path, {"Authorization": "Bearer " + self.token, "Accept": "application/json"})

    def post(self, path, raw=False):
        return self._req("POST", path, {"Authorization": "Bearer " + self.token, "Accept": "application/json"}, b"", raw=raw)

    def logout(self):
        try:
            if self.token and self.kind == "basic":  # OAuth 權杖會自己過期，不必登出
                self.post("/api/v1/auth/invalidate-token")
        except Exception:
            pass

    def member_ids(self):
        name = CFG["groupName"]
        path = "/JSSResource/mobiledevicegroups/name/" + urllib.parse.quote(name, safe="")
        group = self.get(path)["mobile_device_group"]
        members = group.get("mobile_devices")
        if group.get("name") != name or not isinstance(members, list):
            raise ValueError("群組名稱或成員格式不符，停止更新")
        ids = [str(item["id"]) for item in members]
        if not all(re.fullmatch("[1-9][0-9]*", i) for i in ids):
            raise ValueError("群組含無效 ID")
        return ids

    def mobile_devices(self):
        ids = self.member_ids()
        out = []
        for did in dict.fromkeys(ids):
            row = self.get(f"/api/v2/mobile-devices/{did}/detail")
            if str(row.get("mobileDeviceId", row.get("id"))) != did:
                raise ValueError("回傳裝置不符，停止更新")
            general = dict(row.get("general") or row)
            for target, alt in (("displayName","name"),("lastInventoryUpdateDate","lastInventoryUpdateTimestamp"),("lastContactDate","lastContactTime")):
                if not general.get(target):
                    general[target] = general.get(alt) or row.get(alt)
            hardware = row.get("hardware") or row.get("ios") or row
            if "batteryLevel" not in hardware and "batteryLevel" not in row:
                raise ValueError("無法辨識 Jamf 電量欄位")
            out.append(dict(mobileDeviceId=did, general=general,
                            hardware=dict(model=hardware.get("model") or row.get("model"),
                                          batteryLevel=hardware.get("batteryLevel", row.get("batteryLevel")))))
        return out


def parse_time(s):
    if not s:
        return None
    try:
        value = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except (ValueError, TypeError, AttributeError):
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def iso(t):
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if t else None


def is_night(t: dt.datetime):
    hm = t.astimezone(TPE).timetuple()[3:5]
    if NIGHT_START <= NIGHT_END:
        return NIGHT_START <= hm < NIGHT_END
    return hm >= NIGHT_START or hm < NIGHT_END  # 例如 22:00～06:00 跨過午夜


def night_date(t: dt.datetime):
    """這筆回報屬於哪一晚：跨午夜的時段（例如 22:00～06:00）算到隔天。"""
    local = t.astimezone(TPE)
    if NIGHT_START > NIGHT_END and local.timetuple()[3:5] >= NIGHT_START:
        local += dt.timedelta(days=1)
    return local.strftime("%Y-%m-%d")


def charged_since(hist, since_iso, rise=2):
    """從某次回報之後，電量有沒有比途中最低點高出 rise% 以上（代表有接上充電）。"""
    t0 = parse_time(since_iso)
    low = None
    for t, b in hist:
        if parse_time(t) < t0:
            continue
        if low is not None and b >= low + rise:
            return True
        low = b if low is None else min(low, b)
    return False


def thin_history(hist):
    """hist 已依時間排序。每 30 分鐘一筆全留的話幾天就爆量，所以舊紀錄抽樣，才能留滿 14 天。"""
    if not hist:
        return []
    full_from = parse_time(hist[-1][0]) - dt.timedelta(hours=HISTORY_FULL_HOURS)
    old, recent = {}, []
    for p in hist:
        t = parse_time(p[0])
        if t >= full_from:
            recent.append(p)
        else:
            old[int(t.timestamp() // (HISTORY_BUCKET_HOURS * 3600))] = p  # 同一時段只留最後一筆
    return (list(old.values()) + recent)[-HISTORY_MAX:]


def build(devs, prev, now):
    prev_by_id = {str(d["id"]): d for d in prev.get("devices", [])}
    cutoff = now - dt.timedelta(days=HISTORY_DAYS)
    out = []
    for x in devs:
        g, h, ul = x.get("general") or {}, x.get("hardware") or {}, x.get("userAndLocation") or {}
        did = str(x.get("mobileDeviceId"))
        name = g.get("displayName") or ""
        user = ul.get("username") or ""
        cart, cart_label, kind, slot = "ALL", CFG["groupName"], "student", None
        bat = h.get("batteryLevel")
        rep = parse_time(g.get("lastInventoryUpdateDate"))
        contact = parse_time(g.get("lastContactDate"))

        hist = [list(p) for p in prev_by_id.get(did, {}).get("history", [])]
        if rep and bat is not None and all(p[0] != iso(rep) for p in hist):
            hist.append([iso(rep), bat])
        # 依時間排好：Jamf 偶爾會把「回報時間」倒回比較舊的一筆，不排序的話最新一筆會算錯
        uniq = {p[0]: p for p in hist if parse_time(p[0]) and parse_time(p[0]) >= cutoff}  # 同一時間只留一筆
        hist = thin_history(sorted(uniq.values(), key=lambda p: parse_time(p[0])))

        flags = []
        night_of = None  # 「半夜沒充飽」是哪一晚（台灣日期），每晚各提醒一次
        age_h = (now - rep).total_seconds() / 3600 if rep else None
        if bat is not None:
            if bat < CRITICAL:
                flags.append("critical")
            elif bat < LOW:
                flags.append("low")
        if age_h is None or age_h > STALE_HOURS:
            flags.append("stale")
        if kind == "student":
            # 半夜（預設 00:00–07:30）回報時電量還不到 80% → 很可能整晚沒充到電
            recent_night = [p for p in hist if is_night(parse_time(p[0]))
                            and (now - parse_time(p[0])).total_seconds() < 20 * 3600]
            # 但之後若已回升到 80% 以上，或半夜之後電量開始往上升（線重新插好、有在充），就不必再追
            if recent_night and recent_night[-1][1] < NIGHT_FULL and hist[-1][1] < NIGHT_FULL \
                    and not charged_since(hist, recent_night[-1][0]):
                flags.append("night")
                night_of = night_date(parse_time(recent_night[-1][0]))
            # 跟「至少 2 小時前」的那次回報比：兩次都低於 50%，而且沒有回升
            # （回報間隔不固定，所以找「至少 2 小時前」的那一筆來比，不只比相鄰兩次）
            if len(hist) >= 2:
                t2, b2 = parse_time(hist[-1][0]), hist[-1][1]
                older = [p for p in hist[:-1] if (t2 - parse_time(p[0])).total_seconds() >= 2 * 3600]
                if older:
                    b1 = older[-1][1]
                    if b1 < LOW and b2 < LOW and b2 <= b1 + 2:
                        flags.append("persist")
        trend = None
        if len(hist) >= 2 and rep and hist[-1][0] == iso(rep):
            trend = hist[-1][1] - hist[-2][1]

        out.append({
            "id": did, "name": name.strip() or f"iPad-{did}", "user": "", "cart": cart, "cartLabel": cart_label,
            "kind": kind, "slot": slot, "model": h.get("model") or "", "battery": bat,
            "reportedAt": iso(rep), "contactAt": iso(contact), "trend": trend,
            "flags": flags, "nightOf": night_of, "history": hist,
        })
    return out


def summarize(devices):
    s = {"total": len(devices)}
    for f in ("critical", "low", "night", "persist", "stale"):
        s[f] = sum(1 for d in devices if f in d["flags"])
    s["needCheck"] = sum(1 for d in devices if d["kind"] == "student" and "stale" not in d["flags"] and
                         any(f in d["flags"] for f in ("critical", "low", "night", "persist")))
    return s


ALERT_FLAGS = ("critical", "night", "persist")


def alert_tags(d):
    """這台現在要通知的標記；「半夜沒充飽」帶上是哪一晚，例如 night@2026-11-27。"""
    tags = {f for f in d["flags"] if f in ALERT_FLAGS and f != "night"}
    if "night" in d["flags"]:
        tags.add("night@" + (d.get("nightOf") or ""))
    return tags


def notify(devices, prev, now):
    """同一台平板出現「新的」問題標記才推播。

    alerted 記的是每台「已經通知過的標記」，例如 {"123": "critical,night@2026-11-27"}。
    平板每小時回報一次也不會重複通知；某個標記解除後又出現，才會再通知。
    「半夜沒充飽」每晚各算一次：前一晚通知過、隔天半夜還是沒充飽，會再提醒一次。
    """
    hook = os.environ.get("GCHAT_WEBHOOK")
    by_id = {d["id"]: d for d in devices}
    known = {}
    for k, v in prev.get("alerted", {}).items():
        d = by_id.get(k)
        if not d:
            continue
        cur = alert_tags(d)
        if re.match(r"\d{4}-", str(v)):
            # 舊格式（記回報時間）：當作現在的標記都通知過了，避免改版後一次重推；
            # 「連續低電量」是這版才修好的判斷，第一次出現仍要通知
            known[k] = cur - {"persist"}
        else:
            old = set(filter(None, str(v).split(",")))
            if "night" in old:  # 沒有日期的舊寫法：當作這一晚已經通知過
                old = (old - {"night"}) | {t for t in cur if t.startswith("night@")}
            known[k] = old & cur  # 已解除的標記拿掉，之後再出現會再通知
    fresh = []
    for d in devices:
        if (d["kind"] == "student" and d["reportedAt"] and "stale" not in d["flags"]
                and alert_tags(d) - known.get(d["id"], set())):
            fresh.append(d)
    if hook and fresh:
        reason = {"critical": "電量危險", "night": "半夜沒充飽", "persist": "連續低電量"}
        batch = sorted(fresh, key=lambda d: (d["cart"], d["slot"] or 0))[:30]
        lines = [f"🔋 *平板電量警示*（{now.astimezone(TPE):%m/%d %H:%M}）本次列出 {len(batch)} 台需要檢查的平板："]
        for d in batch:
            tags = "、".join(reason[f] for f in d["flags"] if f in reason)
            lines.append(f"• {d['name']} {d['battery']}%｜{tags}")
        site = os.environ.get("SITE_URL")
        if site:
            lines.append(f"👉 監控後台：{site}")
        try:
            req = urllib.request.Request(hook, method="POST", data=json.dumps({"text": chr(10).join(lines)}).encode(),
                                         headers={"Content-Type": "application/json; charset=UTF-8"})
            urllib.request.urlopen(req, timeout=20).read()
            for d in batch:  # 只記實際列出的平板；其餘留待下一輪推播
                known[d["id"]] = known.get(d["id"], set()) | alert_tags(d)
            log(f"已推播 {len(batch)} 台，另有 {len(fresh) - len(batch)} 台待下次推播")
        except Exception as e:  # 推播失敗不影響後台更新
            log("推播失敗：", type(e).__name__)
    # 只保留還有問題標記的平板，避免紀錄無限長大
    return {k: ",".join(sorted(v)) for k, v in known.items() if v}


def load_previous(path):
    """讀取並檢查上一輪資料；損壞或缺失時停止，避免以空資料覆蓋歷史。"""
    with open(path, encoding="utf-8") as f:
        prev = json.load(f)
    if not isinstance(prev, dict) or not parse_time(prev.get("generatedAt")):
        raise ValueError("上一輪資料缺少有效的產生時間")
    devices, alerted = prev.get("devices"), prev.get("alerted")
    if not isinstance(devices, list) or not isinstance(alerted, dict):
        raise ValueError("上一輪資料缺少裝置清單或通知狀態")
    if any(not isinstance(d, dict) or "id" not in d or not isinstance(d.get("history"), list) for d in devices):
        raise ValueError("上一輪裝置紀錄格式不正確")
    return prev


def add_usage(devices, prev, path, now):
    """使用事件檔只收 Jamf ID 和實際 App 使用時間，保留當月及前 12 個月。"""
    import csv
    local = dt.timezone(dt.timedelta(hours=8))
    today = now.astimezone(local).date()
    first = today.replace(year=today.year-1, day=1).isoformat()
    old = {str(d["id"]): d.get("usageDates", []) for d in prev.get("devices", [])}
    days = {str(d["id"]): {day for day in old.get(str(d["id"]), []) if first <= day <= today.isoformat()} for d in devices}
    if path:
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = csv.DictReader(f)
            if not {"mobileDeviceId", "usedAt"} <= set(rows.fieldnames or []):
                raise ValueError("缺少 mobileDeviceId 或 usedAt")
            for r in rows:
                key = r["mobileDeviceId"].strip()
                if key not in days:
                    continue
                stamp = dt.datetime.fromisoformat(r["usedAt"].strip().replace("Z", "+00:00"))
                if stamp.tzinfo is None or stamp > now:
                    raise ValueError(f"第 {rows.line_num} 列時間缺少時區或晚於現在")
                day = stamp.astimezone(local).date().isoformat()
                if day >= first:
                    days[key].add(day)
    for d in devices:
        d["usageDates"] = sorted(days[str(d["id"])])
    return today.strftime("%Y-%m")


def request_inventory(jamf, devs, prev, now):
    mode = os.getenv("INVENTORY_MODE", "off")
    target = os.getenv("TEST_DEVICE_ID", "").strip()
    stamps = dict(prev.get("inventoryRequests", {}))
    current = {str(d["mobileDeviceId"]): d for d in devs}
    stamps = {k:v for k,v in stamps.items() if k in current}
    if mode not in ("check", "single", "auto"):
        return stamps
    if mode == "single" and target not in current:
        log("指定 ID 不在群組內，未發送")
        return stamps
    if mode == "check" and target and target not in current:
        log("指定 ID 不在群組內，未檢查")
        return stamps
    counts = dict(近期=0, 冷卻=0, 等待中=0, 可送=0, 已受理=0, 略過=0)
    for did, d in current.items():
        if mode != "auto" and target and did != target:
            continue
        last = parse_time(stamps.get(did))
        if last and now-last < dt.timedelta(hours=6):
            counts["冷卻"] += 1
            continue
        gen = d["general"]
        report = parse_time(gen.get("lastInventoryUpdateDate"))
        if gen.get("managed") is False or not re.fullmatch("[1-9][0-9]*", did):
            counts["略過"] += 1
            continue
        if mode == "auto" or (mode == "check" and not target):
            if not report:
                counts["略過"] += 1
                continue
            if now-report <= dt.timedelta(hours=3):
                counts["近期"] += 1
                continue
        stage = "命令歷史"
        try:
            history = jamf.get(f"/JSSResource/mobiledevicehistory/id/{did}/subset/ManagementCommands")
            pending = history["mobile_device_history"]["management_commands"]["pending"]
            if not isinstance(pending, list):
                raise ValueError()
            if pending:
                counts["等待中"] += 1
                continue
            counts["可送"] += 1
            if mode == "check":
                continue
            stage = "重新確認群組"
            if did not in jamf.member_ids():
                counts["略過"] += 1
                continue
            stage = "更新資產"
            stamps[did] = iso(dt.datetime.now(UTC))
            jamf.post(f"/JSSResource/mobiledevicecommands/command/UpdateInventory/id/{did}",raw=True)
            counts["已受理"] += 1
        except urllib.error.HTTPError as exc:
            if stage == "更新資產" and exc.code in (400,401,403,404,405):
                stamps.pop(did,None)
            log(f"::warning::{stage} HTTP {exc.code}，停止本輪主動清查")
            break
        except (OSError, ValueError, KeyError, TypeError):
            log(f"::warning::{stage} 無法驗證，停止本輪主動清查")
            break
    log("主動清查",mode,counts)
    return stamps


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prev", default=None)
    ap.add_argument("--out", default="site/data.json")
    ap.add_argument("--config", default=None, help="預設是專案根目錄的 config.json")
    ap.add_argument("--usage", help="實際 App 使用事件 CSV")
    a = ap.parse_args()
    a.prev = a.prev or a.out
    load_config(a.config)
    if CFG.get("groupName") != "資推組平板":
        raise SystemExit("監控群組不符")
    prev = load_previous(a.prev) if os.path.exists(a.prev) else {}
    if prev and prev.get("groupName") != CFG["groupName"]:
        raise SystemExit("歷史紀錄群組不符")
    now = dt.datetime.now(UTC)
    jamf = Jamf(os.environ["JAMF_URL"])
    try:
        devs = jamf.login_and_fetch()
        if not devs:
            raise SystemExit("群組空白，請確認成員及權限")
        requests = request_inventory(jamf, devs, prev, now)
    finally:
        jamf.logout()

    devices = build(devs, prev, now)
    data = {
        "usageMonth": add_usage(devices, prev, a.usage, now),
        "generatedAt": iso(now), "groupName": CFG["groupName"],
        "school": CFG.get("school", {}),
        "thresholds": {"low": LOW, "critical": CRITICAL, "nightFull": NIGHT_FULL, "staleHours": STALE_HOURS,
                       "nightStart": "%02d:%02d" % NIGHT_START, "nightEnd": "%02d:%02d" % NIGHT_END},
        "carts": [label for _, label, _ in CARTS] + [OTHER],
        # 詳情窗「到 Jamf 排查」按鈕用：只放主機網址（登入仍需網管自己輸入帳密），不放任何帳密
        "jamfUrl": "",
        "summary": summarize(devices),
        "devices": devices,
        "alerted": notify(devices, prev, now),
        "inventoryRequests": requests,
    }
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(a.out + ".tmp", a.out)
    log("完成：", json.dumps(data["summary"], ensure_ascii=False))


if __name__ == "__main__":
    main()
