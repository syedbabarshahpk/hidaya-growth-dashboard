#!/usr/bin/env python3
"""
Hidaya 24/7 API Health & Credit/Quota Monitor
Checks all 10 critical external APIs Hidaya depends on (including real 1-token AI
inference probes to catch out-of-credit / quota exhaustion errors), updates
api_health.json for the Hidaya Growth Command dashboard, and sends instant
WhatsApp alerts on UP -> DOWN and DOWN -> UP state transitions.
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


def _extract_error_msg(body):
    try:
        data = json.loads(body)
        err = data.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("status") or err.get("code") or ""
            return str(msg).strip()[:120]
        if isinstance(err, str):
            return err.strip()[:120]
    except Exception:
        pass
    return ""


def _validate_groq(code, body, has_key):
    if not has_key:
        if code in (200, 401):
            return True, f"Edge Only ({code}) - add GROQ_API_KEY for credit check"
        return False, f"HTTP {code}"

    msg = _extract_error_msg(body)
    low = (msg + " " + body[:300]).lower()
    if code == 200:
        try:
            data = json.loads(body)
            if data.get("choices"):
                return True, "Live Inference & Credits OK"
        except Exception:
            pass
        return False, "Empty Groq completion response"
    if code == 402 or "insufficient_quota" in low or "billing" in low or "credit" in low or "balance" in low:
        return False, f"OUT OF CREDIT / BILLING LIMIT (HTTP {code})"
    if code == 429 or "rate_limit" in low or "quota" in low:
        return False, f"QUOTA / RATE LIMIT EXHAUSTED (HTTP {code})"
    if code == 401 or "invalid_api_key" in low:
        return False, f"INVALID / REVOKED API KEY (HTTP {code})"
    if code == 403:
        return False, f"ACCESS DENIED / ACCOUNT BLOCKED (HTTP {code})"
    return False, f"HTTP {code}" + (f": {msg}" if msg else "")


def _validate_gemini(code, body, has_key):
    if not has_key:
        if code in (200, 400, 403):
            return True, f"Edge Only ({code}) - add GEMINI_API_KEY for credit check"
        return False, f"HTTP {code}"

    msg = _extract_error_msg(body)
    low = (msg + " " + body[:300]).lower()
    if code == 200:
        try:
            data = json.loads(body)
            if data.get("candidates"):
                return True, "Live Inference & Credits OK"
        except Exception:
            pass
        return False, "Empty Gemini response"
    if code == 429 or "resource_exhausted" in low or "quota" in low:
        return False, f"OUT OF CREDIT / QUOTA EXHAUSTED (HTTP {code})"
    if code == 403 or "billing" in low or "permission_denied" in low:
        return False, f"BILLING DISABLED / KEY BLOCKED (HTTP {code})"
    if code == 400 and ("api_key_invalid" in low or "api key not valid" in low):
        return False, f"INVALID API KEY (HTTP {code})"
    return False, f"HTTP {code}" + (f": {msg}" if msg else "")


def _validate_google_places(code, body, has_key):
    if not has_key:
        if code in (200, 400, 403):
            return True, f"Edge Only ({code}) - add GOOGLE_MAPS_API_KEY for billing check"
        return False, f"HTTP {code}"

    msg = _extract_error_msg(body)
    low = (msg + " " + body[:300]).lower()
    if code == 200:
        try:
            data = json.loads(body)
            if isinstance(data.get("places"), list):
                return True, "Live Places API & Billing OK"
        except Exception:
            pass
        return True, "HTTP 200 OK"
    if code == 429 or "resource_exhausted" in low or "quota" in low:
        return False, f"QUOTA EXHAUSTED (HTTP {code})"
    if code == 403 or "billing" in low or "permission_denied" in low:
        return False, f"BILLING DISABLED / KEY DENIED (HTTP {code})"
    if code == 400 and ("api_key_invalid" in low or "api key not valid" in low):
        return False, f"INVALID API KEY (HTTP {code})"
    return False, f"HTTP {code}" + (f": {msg}" if msg else "")


def build_checks():
    today = datetime.datetime.now(datetime.timezone.utc)
    y, m = today.year, today.month
    groq_key = os.environ.get("GROQ_API_KEY", "").strip()
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    maps_key = os.environ.get("GOOGLE_MAPS_API_KEY", "").strip()

    checks = [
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
            "name": "Groq AI API (Inference & Credits)",
            "category": "AI",
            "feature": "Idrak AI, Hadith Search & Tafseer",
            "method": "POST" if groq_key else "GET",
            "url": (
                "https://api.groq.com/openai/v1/chat/completions"
                if groq_key
                else "https://api.groq.com/openai/v1/models"
            ),
            "headers": (
                {
                    "User-Agent": "HidayaHealthMonitor/1.0",
                    "Authorization": f"Bearer {groq_key}",
                    "Content-Type": "application/json",
                }
                if groq_key
                else {"User-Agent": "HidayaHealthMonitor/1.0"}
            ),
            "body": (
                json.dumps({
                    "model": "openai/gpt-oss-20b",
                    "messages": [{"role": "user", "content": "hi"}],
                    "max_tokens": 1,
                    "temperature": 0,
                }).encode("utf-8")
                if groq_key
                else None
            ),
            "validate": lambda c, b: _validate_groq(c, b, bool(groq_key)),
        },
        {
            "id": "gemini_ai",
            "name": "Google Gemini AI (Inference & Credits)",
            "category": "AI",
            "feature": "Umrah Q&A & AI Fallback",
            "method": "POST" if gemini_key else "GET",
            "url": (
                f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={gemini_key}"
                if gemini_key
                else "https://generativelanguage.googleapis.com/v1beta/models"
            ),
            "headers": (
                {"User-Agent": "HidayaHealthMonitor/1.0", "Content-Type": "application/json"}
                if gemini_key
                else {"User-Agent": "HidayaHealthMonitor/1.0"}
            ),
            "body": (
                json.dumps({
                    "contents": [{"parts": [{"text": "hi"}]}],
                    "generationConfig": {"maxOutputTokens": 1},
                }).encode("utf-8")
                if gemini_key
                else None
            ),
            "validate": lambda c, b: _validate_gemini(c, b, bool(gemini_key)),
        },
        {
            "id": "google_places_mosques",
            "name": "Google Places API (Nearby Mosques)",
            "category": "Location",
            "feature": "Mosque Finder & Google Cloud Billing",
            "method": "POST",
            "url": "https://places.googleapis.com/v1/places:searchText",
            "headers": (
                {
                    "User-Agent": "HidayaHealthMonitor/1.0",
                    "Content-Type": "application/json",
                    "X-Goog-Api-Key": maps_key,
                    # Essentials (IDs Only) SKU on searchText is $0.00 unlimited free
                    "X-Goog-FieldMask": "places.id",
                }
                if maps_key
                else {
                    "User-Agent": "HidayaHealthMonitor/1.0",
                    "Content-Type": "application/json",
                }
            ),
            "body": json.dumps({"textQuery": "mosque in Doha", "maxResultCount": 1}).encode("utf-8"),
            "validate": lambda c, b: _validate_google_places(c, b, bool(maps_key)),
        },
    ]
    return checks


def run_single_check(check):
    t0 = time.time()
    req = urllib.request.Request(
        check["url"],
        data=check.get("body"),
        method=check["method"],
        headers=check["headers"],
    )
    code = 0
    body = ""
    err_msg = ""
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            code = resp.status
            if check["method"] != "HEAD":
                body = resp.read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        code = e.code
        try:
            body = e.read().decode("utf-8", "ignore") if check["method"] != "HEAD" else ""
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


def _post_json(url, payload, headers):
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, resp.read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read().decode("utf-8", "ignore")
        except Exception:
            return e.code, ""
    except Exception as e:
        return 0, str(e)


def send_whatsapp_alert(body_text):
    phone_id = os.environ.get("WA_PHONE_NUMBER_ID", "").strip()
    token = os.environ.get("WA_ACCESS_TOKEN", "").strip()
    to_num = "".join(ch for ch in os.environ.get("WA_TO_NUMBER", "") if ch.isdigit())
    template_name = os.environ.get("WA_TEMPLATE_NAME", "").strip()
    template_lang = os.environ.get("WA_TEMPLATE_LANG", "en_US").strip() or "en_US"

    if not (phone_id and token and to_num):
        print("[Alert] WhatsApp secrets not configured; skipping WhatsApp send.")
        return False

    url = f"https://graph.facebook.com/v23.0/{phone_id}/messages"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    # 1. Try direct text message (works anytime within 24h of messaging your bot)
    text_payload = {
        "messaging_product": "whatsapp",
        "to": to_num,
        "type": "text",
        "text": {"preview_url": False, "body": body_text},
    }
    status, resp_body = _post_json(url, text_payload, headers)
    if 200 <= status < 300:
        print(f"[Alert] WhatsApp text sent: HTTP {status}")
        return True

    print(f"[Alert] WhatsApp text failed (HTTP {status}): {resp_body[:200]}")

    # 2. Optional approved template fallback (bypasses Meta's 24-hour customer window)
    if template_name:
        tpl_payload = {
            "messaging_product": "whatsapp",
            "to": to_num,
            "type": "template",
            "template": {
                "name": template_name,
                "language": {"code": template_lang},
            },
        }
        t_status, t_body = _post_json(url, tpl_payload, headers)
        if 200 <= t_status < 300:
            print(f"[Alert] WhatsApp template '{template_name}' sent: HTTP {t_status}")
            return True
        print(f"[Alert] WhatsApp template failed (HTTP {t_status}): {t_body[:200]}")

    return False


def send_ntfy_alert(title, body_text, urgent=True):
    """Optional zero-config push alert via ntfy.sh (never expires like WhatsApp 24h window)."""
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        return False
    url = f"https://ntfy.sh/{topic}"
    req = urllib.request.Request(
        url,
        data=body_text.encode("utf-8"),
        headers={
            "Title": title,
            "Priority": "high" if urgent else "default",
            "Click": "https://syedbabarshahpk.github.io/hidaya-growth-dashboard/",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            print(f"[Alert] ntfy push sent: HTTP {resp.status}")
            return 200 <= resp.status < 300
    except Exception as e:
        print(f"[Alert] ntfy push failed: {e}")
        return False


def dispatch_alert(title, body_text, urgent=True):
    send_whatsapp_alert(body_text)
    send_ntfy_alert(title, body_text, urgent=urgent)


def main():
    checks = build_checks()
    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(run_single_check, checks))

    # Immediate 1.5s retry for any failed check to prevent transient false alarms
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
        "creditChecksEnabled": {
            "groq": bool(os.environ.get("GROQ_API_KEY", "").strip()),
            "gemini": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
            "googlePlaces": bool(os.environ.get("GOOGLE_MAPS_API_KEY", "").strip()),
        },
        "alertsConfigured": {
            "whatsapp": bool(
                os.environ.get("WA_PHONE_NUMBER_ID", "").strip()
                and os.environ.get("WA_ACCESS_TOKEN", "").strip()
                and os.environ.get("WA_TO_NUMBER", "").strip()
            ),
            "ntfy": bool(os.environ.get("NTFY_TOPIC", "").strip()),
        },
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
            "🔴⬇️ *HIDAYA API ALERT — SERVICE DOWN*",
            "───────────────",
            f"Time: {now_ksa}",
            "",
        ]
        for r in newly_down:
            lines.append(f"🔴⬇️ *{r['name']}*\n  Impact: {r['feature']}\n  Error: {r['detail']} ({r['latencyMs']}ms)")
        lines.append("\nDashboard: https://syedbabarshahpk.github.io/hidaya-growth-dashboard/")
        dispatch_alert(f"Hidaya API DOWN ({len(newly_down)} service)", "\n".join(lines), urgent=True)

    if reminders:
        lines = [
            "🔴⬇️ *HIDAYA API ALERT — STILL DOWN*",
            "───────────────",
            f"Time: {now_ksa}",
            "",
        ]
        for r in reminders:
            lines.append(f"🔴⬇️ *{r['name']}* (down {r['downtime']})\n  Impact: {r['feature']}\n  Error: {r['detail']}")
        dispatch_alert(f"Hidaya API STILL DOWN ({len(reminders)})", "\n".join(lines), urgent=True)

    if recovered:
        lines = [
            "🟢⬆️ *HIDAYA API RECOVERED*",
            "───────────────",
            f"Time: {now_ksa}",
            "",
        ]
        for r in recovered:
            lines.append(f"🟢⬆️ *{r['name']}* (back online after {r['downtime']}, {r['latencyMs']}ms)")
        dispatch_alert("Hidaya API RECOVERED", "\n".join(lines), urgent=False)


if __name__ == "__main__":
    main()
