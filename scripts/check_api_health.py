#!/usr/bin/env python3
"""
Hidaya 24/7 API Health Monitor
Checks all 9 critical external APIs Hidaya depends on, updates api_health.json
for the Hidaya Growth Command dashboard, and sends instant WhatsApp alerts on
UP -> DOWN and DOWN -> UP state transitions (when WA secrets are configured).
"""

import datetime
import json
import os
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_FILE = os.path.join(REPO_ROOT, "api_health.json")
MAX_HISTORY = 36
REMINDER_COOLDOWN_SEC = 7200  # 2 hours


def build_checks():
    today = datetime.datetime.now(datetime.timezone.utc)
    y, m = today.year, today.month
    groq_key = os.environ.get("GROQ_API_KEY", "").strip()
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()

    return [
        {
            "id": "aladhan_calendar_canonical",
            "name": "Aladhan Prayer Calendar (v2.2+)",
            "category": "Prayer Times",
            "feature": "Home Prayer Times & Notifications",
            "method": "GET",
            "url": f"https://api.aladhan.com/v1/calendarByCity/{y}/{m}?city=Doha&country=QA&method=4&school=0",
            "headers": {"User-Agent": "HidayaHealthMonitor/1.0"},
            "validate": lambda c, b: (
                (True, "OK")
                if c == 200 and bool(json.loads(b).get("data", [{}])[0].get("timings", {}).get("Fajr"))
                else (False, f"HTTP {c}")
            ),
        },
        {
            "id": "aladhan_calendar_legacy_prod",
            "name": "Aladhan Prayer Calendar (PROD)",
            "category": "Prayer Times",
            "feature": "Live App Store / Play Store Prayer Times",
            "method": "GET",
            "url": f"https://api.aladhan.com/v1/calendarByCity?city=Doha&country=QA&month={m}&year={y}&method=4&school=0",
            "headers": {"User-Agent": "HidayaHealthMonitor/1.0"},
            "validate": lambda c, b: (
                (True, "OK")
                if c == 200 and bool(json.loads(b).get("data", [{}])[0].get("timings", {}).get("Fajr"))
                else (False, f"HTTP {c}")
            ),
        },
        {
            "id": "quran_chapters",
            "name": "Quran.com Chapters & Text (v4)",
            "category": "Quran",
            "feature": "Surah Index, Arabic Uthmani & Translations",
            "method": "GET",
            "url": "https://api.quran.com/api/v4/chapters?language=en",
            "headers": {"User-Agent": "HidayaHealthMonitor/1.0"},
            "validate": lambda c, b: (
                (True, "114 chapters")
                if c == 200 and len(json.loads(b).get("chapters", [])) >= 114
                else (False, f"HTTP {c}")
            ),
        },
        {
            "id": "quran_tafsir",
            "name": "Quran.com Tafsir Ibn Kathir",
            "category": "Quran",
            "feature": "English Ayah Tafseer (ID 169)",
            "method": "GET",
            "url": "https://api.quran.com/api/v4/tafsirs/169/by_ayah/1:1",
            "headers": {"User-Agent": "HidayaHealthMonitor/1.0"},
            "validate": lambda c, b: (
                (True, "OK")
                if c == 200 and bool(json.loads(b).get("tafsir", {}).get("text"))
                else (False, f"HTTP {c}")
            ),
        },
        {
            "id": "qurancdn_gapless_audio",
            "name": "QuranCDN Gapless Audio (QDC)",
            "category": "Audio",
            "feature": "Gapless Surah Recitation & Word Highlighting",
            "method": "GET",
            "url": "https://api.qurancdn.com/api/qdc/audio/reciters/7/audio_files?chapter=1&segments=true",
            "headers": {"User-Agent": "HidayaHealthMonitor/1.0"},
            "validate": lambda c, b: (
                (True, "OK")
                if c == 200 and bool(json.loads(b).get("audio_files", [{}])[0].get("audio_url"))
                else (False, f"HTTP {c}")
            ),
        },
        {
            "id": "verses_audio_cdn",
            "name": "Quran MP3 CDN (verses.quran.com)",
            "category": "Audio",
            "feature": "Per-Ayah & Reciter Preview MP3s",
            "method": "HEAD",
            "url": "https://verses.quran.com/Alafasy/mp3/001001.mp3",
            "headers": {"User-Agent": "HidayaHealthMonitor/1.0"},
            "validate": lambda c, b: (True, f"HTTP {c}") if 200 <= c < 300 else (False, f"HTTP {c}"),
        },
        {
            "id": "nominatim_city_search",
            "name": "OpenStreetMap Nominatim",
            "category": "Location",
            "feature": "City Picker & Geolocation Search",
            "method": "GET",
            "url": "https://nominatim.openstreetmap.org/search?q=Doha&format=json&limit=1",
            "headers": {"User-Agent": "HidayaHealthMonitor/1.0 (https://hidayatheapp.com)", "Accept-Language": "en"},
            "validate": lambda c, b: (
                (True, "OK")
                if c == 200 and len(json.loads(b)) > 0 and bool(json.loads(b)[0].get("lat"))
                else (False, f"HTTP {c}")
            ),
        },
        {
            "id": "groq_ai",
            "name": "Groq AI API",
            "category": "AI",
            "feature": "Idrak AI, Hadith Search & Tafseer",
            "method": "GET",
            "url": "https://api.groq.com/openai/v1/models",
            "headers": (
                {"User-Agent": "HidayaHealthMonitor/1.0", "Authorization": f"Bearer {groq_key}"}
                if groq_key
                else {"User-Agent": "HidayaHealthMonitor/1.0"}
            ),
            "validate": lambda c, b: (
                ((True, "Authenticated OK") if c == 200 else (False, f"HTTP {c}"))
                if groq_key
                else ((True, f"Edge OK ({c})") if c in (200, 401) else (False, f"HTTP {c}"))
            ),
        },
        {
            "id": "gemini_ai",
            "name": "Google Gemini AI API",
            "category": "AI",
            "feature": "Umrah Q&A & AI Fallback",
            "method": "GET",
            "url": (
                f"https://generativelanguage.googleapis.com/v1beta/models?key={gemini_key}"
                if gemini_key
                else "https://generativelanguage.googleapis.com/v1beta/models"
            ),
            "headers": {"User-Agent": "HidayaHealthMonitor/1.0"},
            "validate": lambda c, b: (
                ((True, "Authenticated OK") if c == 200 else (False, f"HTTP {c}"))
                if gemini_key
                else ((True, f"Edge OK ({c})") if c in (200, 400, 403) else (False, f"HTTP {c}"))
            ),
        },
    ]


def run_single_check(check):
    t0 = time.time()
    req = urllib.request.Request(check["url"], method=check["method"], headers=check["headers"])
    code = 0
    body = ""
    err_msg = ""
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            code = resp.status
            if check["method"] == "GET":
                body = resp.read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        code = e.code
        try:
            body = e.read().decode("utf-8", "ignore") if check["method"] == "GET" else ""
        except Exception:
            body = ""
    except Exception as e:
        err_msg = str(e)[:120]

    ms = int(round((time.time() - t0) * 1000))
    if err_msg:
        ok, detail = False, err_msg
    else:
        try:
            ok, detail = check["validate"](code, body)
        except Exception as e:
            ok, detail = False, f"Parse error: {str(e)[:80]}"

    return {
        "id": check["id"],
        "name": check["name"],
        "category": check["category"],
        "feature": check["feature"],
        "ok": bool(ok),
        "httpCode": code,
        "latencyMs": ms,
        "detail": detail,
    }


def format_duration(seconds):
    if seconds < 60:
        return f"{seconds}s"
    mins = seconds // 60
    if mins < 60:
        return f"{mins}m"
    return f"{mins // 60}h {mins % 60}m"


def send_whatsapp_alert(body_text):
    phone_id = os.environ.get("WA_PHONE_NUMBER_ID", "").strip()
    token = os.environ.get("WA_ACCESS_TOKEN", "").strip()
    to_num = "".join(ch for ch in os.environ.get("WA_TO_NUMBER", "") if ch.isdigit())
    if not (phone_id and token and to_num):
        print("[Alert] WhatsApp secrets not configured; skipping WhatsApp send.")
        return False

    url = f"https://graph.facebook.com/v23.0/{phone_id}/messages"
    payload = {
        "messaging_product": "whatsapp",
        "to": to_num,
        "type": "text",
        "text": {"preview_url": False, "body": body_text},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            print(f"[Alert] WhatsApp sent: HTTP {resp.status}")
            return 200 <= resp.status < 300
    except Exception as e:
        print(f"[Alert] WhatsApp send failed: {e}")
        return False


def main():
    checks = build_checks()
    with ThreadPoolExecutor(max_workers=9) as pool:
        results = list(pool.map(run_single_check, checks))

    # Immediate 1.5s retry for any failed check to prevent false alarms
    failed_indices = [i for i, r in enumerate(results) if not r["ok"]]
    if failed_indices:
        time.sleep(1.5)
        for idx in failed_indices:
            results[idx] = run_single_check(checks[idx])

    prev_doc = {}
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                prev_doc = json.load(f)
        except Exception:
            prev_doc = {}

    prev_services = {s["id"]: s for s in prev_doc.get("services", []) if isinstance(s, dict) and "id" in s}
    incidents = prev_doc.get("incidents", []) if isinstance(prev_doc.get("incidents"), list) else []

    now_ts = int(time.time())
    ksa_tz = datetime.timezone(datetime.timedelta(hours=3))
    now_ksa = datetime.datetime.now(ksa_tz).strftime("%Y-%m-%d %H:%M KSA")
    now_iso = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    newly_down = []
    recovered = []
    reminders = []
    updated_services = []

    for r in results:
        prev = prev_services.get(r["id"], {})
        was_down = prev.get("status") == "down"
        history = list(prev.get("history", []))
        history.append({"ok": r["ok"], "ms": r["latencyMs"], "t": now_iso})
        history = history[-MAX_HISTORY:]

        up_count = sum(1 for h in history if h.get("ok"))
        uptime_pct = round((up_count / len(history)) * 100, 1) if history else 100.0

        if not r["ok"]:
            down_since = int(prev.get("downSince") or now_ts) if was_down else now_ts
            last_alert_at = int(prev.get("lastAlertAt") or 0)
            if not was_down:
                newly_down.append(r)
                last_alert_at = now_ts
                incidents.insert(0, {
                    "type": "down",
                    "service": r["name"],
                    "feature": r["feature"],
                    "detail": r["detail"],
                    "timeKsa": now_ksa,
                    "timestamp": now_iso,
                })
            elif now_ts - last_alert_at >= REMINDER_COOLDOWN_SEC:
                r_copy = dict(r)
                r_copy["downtime"] = format_duration(now_ts - down_since)
                reminders.append(r_copy)
                last_alert_at = now_ts

            updated_services.append({
                **r,
                "status": "down",
                "downSince": down_since,
                "lastAlertAt": last_alert_at,
                "uptimePct": uptime_pct,
                "history": history,
            })
        else:
            if was_down:
                down_since = int(prev.get("downSince") or now_ts)
                dur = format_duration(max(1, now_ts - down_since))
                r_copy = dict(r)
                r_copy["downtime"] = dur
                recovered.append(r_copy)
                incidents.insert(0, {
                    "type": "recovered",
                    "service": r["name"],
                    "feature": r["feature"],
                    "detail": f"Back online after {dur}",
                    "timeKsa": now_ksa,
                    "timestamp": now_iso,
                })

            updated_services.append({
                **r,
                "status": "up",
                "downSince": None,
                "lastAlertAt": 0,
                "uptimePct": uptime_pct,
                "history": history,
            })

    incidents = incidents[:25]
    healthy_count = sum(1 for s in updated_services if s["ok"])
    down_count = len(updated_services) - healthy_count
    avg_latency = int(round(sum(s["latencyMs"] for s in updated_services) / max(1, len(updated_services))))
    overall_uptime = round(
        sum(s["uptimePct"] for s in updated_services) / max(1, len(updated_services)), 1
    )

    output = {
        "checkedAtIso": now_iso,
        "checkedAtKsa": now_ksa,
        "overallStatus": "operational" if down_count == 0 else "degraded",
        "healthyCount": healthy_count,
        "totalCount": len(updated_services),
        "downCount": down_count,
        "avgLatencyMs": avg_latency,
        "overallUptimePct": overall_uptime,
        "services": updated_services,
        "incidents": incidents,
    }

    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2)

    print(f"[Health] {healthy_count}/{len(updated_services)} healthy | avg {avg_latency}ms | {now_ksa}")
    for s in updated_services:
        print(f"  [{'OK' if s['ok'] else 'DOWN'}] {s['name']} ({s['latencyMs']}ms) - {s['detail']}")

    if newly_down:
        lines = [
            "*HIDAYA API ALERT — SERVICE DOWN*",
            "───────────────",
            f"Time: {now_ksa}",
            "",
        ]
        for r in newly_down:
            lines.append(f"- [DOWN] *{r['name']}*\n  Impact: {r['feature']}\n  Error: {r['detail']} ({r['latencyMs']}ms)")
        lines.append("\nDashboard: https://syedbabarshahpk.github.io/hidaya-growth-dashboard/")
        send_whatsapp_alert("\n".join(lines))

    if reminders:
        lines = [
            "*HIDAYA API ALERT — STILL DOWN*",
            "───────────────",
            f"Time: {now_ksa}",
            "",
        ]
        for r in reminders:
            lines.append(f"- [DOWN {r['downtime']}] *{r['name']}*\n  Impact: {r['feature']}\n  Error: {r['detail']}")
        send_whatsapp_alert("\n".join(lines))

    if recovered:
        lines = [
            "*HIDAYA API RECOVERED*",
            "───────────────",
            f"Time: {now_ksa}",
            "",
        ]
        for r in recovered:
            lines.append(f"- [OK] *{r['name']}* (back online after {r['downtime']}, {r['latencyMs']}ms)")
        send_whatsapp_alert("\n".join(lines))


if __name__ == "__main__":
    main()
