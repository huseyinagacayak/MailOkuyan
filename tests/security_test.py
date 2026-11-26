"""Security test suite against the containers in tests/docker-compose.test.yml.

Run on a fresh stack (it exhausts the login throttle at the end):
    docker compose -f tests/docker-compose.test.yml down -v
    docker compose -f tests/docker-compose.test.yml up -d --build
    python tests/security_test.py
"""
from __future__ import annotations

import asyncio
import base64
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

import requests

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8787"
API = BASE + "/api/v1"
COMPOSE = ["docker", "compose", "-f", str(Path(__file__).parent / "docker-compose.test.yml")]
passed: list[str] = []
failed: list[str] = []
section = ""


def sec(name: str):
    global section
    section = name
    print(f"\n== {name}")


def check(cond, what):
    (passed if cond else failed).append(f"{section}: {what}")
    print(f"  {'ok  ' if cond else 'FAIL'} {what}")


def panel(username, password) -> requests.Session:
    s = requests.Session()
    s.headers["X-MailOkuyan"] = "1"
    r = s.post(API + "/auth/login", json={"username": username, "password": password})
    assert r.ok, r.text
    return s


def bearer(key):
    return {"Authorization": f"Bearer {key}"}


def wait_up():
    for _ in range(90):
        try:
            if requests.get(BASE + "/healthz", timeout=3).ok:
                return
        except requests.RequestException:
            pass
        time.sleep(2)
    raise SystemExit("service did not start")


def in_container(code: str) -> str:
    return subprocess.run(COMPOSE + ["exec", "-T", "mailokuyan", "python", "-c", code],
                          capture_output=True, text=True, timeout=60).stdout.strip()


# =====================================================================================
wait_up()
admin = panel("testadmin", "test-sifre-123")
admin.post(API + "/users", json={"username": "mallory", "password": "mallory-sifre-1"})
mallory = panel("mallory", "mallory-sifre-1")

full_a = admin.post(API + "/keys", json={"name": "a-full", "scopes": ["read", "modify", "send", "accounts"]}).json()
read_a = admin.post(API + "/keys", json={"name": "a-read", "scopes": ["read"]}).json()
full_m = mallory.post(API + "/keys", json={"name": "m-full", "scopes": ["read", "modify", "send", "accounts"]}).json()
A, R, M = bearer(full_a["key"]), bearer(read_a["key"]), bearer(full_m["key"])

acc = {}
for who, pw in (("ali", "ali-sifre"), ("veli", "veli-sifre")):
    r = requests.post(API + "/accounts", headers=A, json={
        "preset": "custom", "email": f"{who}@test.local", "password": pw, "verify_tls": False,
        "imap": {"host": "greenmail", "port": 3143, "security": "none"},
        "smtp": {"host": "greenmail", "port": 3025, "security": "none"}})
    acc[who] = r.json()["id"]
html_att = base64.b64encode(b"<html><script>alert(document.cookie)</script></html>").decode()
xss = '<img src=x onerror="document.title=\'XSS\'">'
requests.post(API + "/send", headers=A, json={
    "account_id": acc["ali"], "to": ["veli@test.local"], "subject": f"Fatura {xss}",
    "text": f"Merhaba <script>document.title='XSS2'</script> {xss}",
    "attachments": [{"filename": "x.html", "content_type": "text/html", "content_base64": html_att}]})
requests.post(API + f"/accounts/{acc['veli']}/sync", headers=A)
msg = None
for _ in range(40):
    ms = requests.get(API + "/messages", headers=A, params={"account_id": acc["veli"]}).json()["messages"]
    if ms:
        msg = ms[0]
        break
    time.sleep(2)
assert msg, "test mail did not arrive"
MID = msg["id"]

# =====================================================================================
sec("A. Kimliksiz erişim (OpenAPI'deki her uç)")
public = {("GET", "/api/v1/setup"), ("POST", "/api/v1/setup"), ("POST", "/api/v1/register"),
          ("POST", "/api/v1/auth/login"), ("GET", "/api/v1/scopes")}
spec = requests.get(BASE + "/openapi.json").json()
open_endpoints = []
for path, ops in spec["paths"].items():
    for method in ops:
        url = BASE + path.replace("{message_id}", str(MID)).replace("{account_id}", str(acc["ali"])) \
            .replace("{key_id}", "1").replace("{user_id}", "1").replace("{index}", "0").replace("{flow_id}", "x")
        r = requests.request(method.upper(), url, json={})
        if (method.upper(), path) not in public and r.status_code != 401:
            open_endpoints.append(f"{method.upper()} {path} -> {r.status_code}")
check(not open_endpoints, f"{sum(len(o) for o in spec['paths'].values())} uçun hepsi kimlik istiyor"
      + (f" (açık: {open_endpoints})" if open_endpoints else ""))
check(requests.post(API + "/setup", json={"code": "x", "username": "evil", "password": "evil-sifre-1"}).status_code == 409,
      "kurulum bittikten sonra /setup kapalı (409)")
check(requests.post(API + "/register", json={"username": "evil", "password": "evil-sifre-1"}).status_code == 403,
      "kendi kendine kayıt kapalı (403)")

sec("B. API anahtarı doğrulama")
check(requests.get(API + "/messages", headers=bearer("mok_" + "A" * 43)).status_code == 401, "uydurma anahtar reddedildi")
check(requests.get(API + "/messages", headers={"Authorization": "Basic " + full_a["key"]}).status_code == 401,
      "Bearer dışı şema reddedildi")
check(requests.get(API + "/messages", params={"api_key": full_a["key"]}).status_code == 401,
      "URL'de anahtar kabul edilmiyor (günlüklere sızmaz)")
keys_list = admin.get(API + "/keys").text
check(full_a["key"] not in keys_list and "key_hash" not in keys_list, "anahtar listesi anahtarın kendisini/özetini vermiyor")

sec("C. Oturum, çerez ve CSRF")
r = requests.post(API + "/auth/login", json={"username": "testadmin", "password": "test-sifre-123"})
cookie = r.headers.get("set-cookie", "")
check("HttpOnly" in cookie and "SameSite=strict" in cookie.replace("Strict", "strict"), "çerez HttpOnly + SameSite=Strict")
s = requests.Session()
s.cookies.update(r.cookies)
check(s.post(API + "/keys", json={"name": "csrf", "scopes": ["read"]}).status_code == 403,
      "özel başlıksız çerezli POST reddedildi (CSRF)")
check(s.get(API + "/me").ok, "çerezli GET çalışıyor")
s.headers["X-MailOkuyan"] = "1"
s.post(API + "/auth/logout")
check(s.get(API + "/me").status_code == 401, "çıkıştan sonra eski oturum geçersiz")
r = requests.options(API + "/messages", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"})
check("access-control-allow-origin" not in {k.lower() for k in r.headers}, "CORS açık değil")

sec("D. Şifre değişince diğer oturumlar kapanıyor")
s1, s2 = panel("mallory", "mallory-sifre-1"), panel("mallory", "mallory-sifre-1")
r = s1.post(API + "/me/password", json={"current": "mallory-sifre-1", "new": "mallory-sifre-2"})
check(r.ok and s2.get(API + "/me").status_code == 401 and s1.get(API + "/me").ok,
      "diğer oturum kapandı, değiştiren oturum açık kaldı")
mallory = s1

sec("E. Başka kullanıcının verisi (IDOR)")
idor = [("GET", f"/messages/{MID}"), ("PATCH", f"/messages/{MID}"), ("DELETE", f"/messages/{MID}"),
        ("POST", f"/messages/{MID}/move"), ("POST", f"/messages/{MID}/reply"), ("POST", f"/messages/{MID}/analyze"),
        ("GET", f"/messages/{MID}/attachments/0"), ("GET", f"/accounts/{acc['ali']}"),
        ("PATCH", f"/accounts/{acc['ali']}"), ("DELETE", f"/accounts/{acc['ali']}"),
        ("POST", f"/accounts/{acc['ali']}/test"), ("POST", f"/accounts/{acc['ali']}/sync"),
        ("GET", f"/accounts/{acc['ali']}/folders")]
bodies = {"PATCH": {"seen": True}, "POST": {"folder": "INBOX", "text": "x"}}
leaks = [f"{m} {p} -> {r.status_code}" for m, p in idor
         if (r := requests.request(m, API + p, headers=M, json=bodies.get(m, {}))).status_code != 404]
check(not leaks, f"{len(idor)} uçta yabancı kayda erişim 404" + (f" (sızan: {leaks})" if leaks else ""))
check(requests.post(API + "/send", headers=M, json={"account_id": acc["ali"], "to": ["x@test.local"],
                                                    "subject": "x", "text": "y"}).status_code == 404,
      "başkasının hesabından mail gönderilemiyor")
check(requests.get(API + "/messages", headers=M).json()["messages"] == [], "liste yalnızca kendi maillerini gösteriyor")
check(requests.get(API + "/messages", headers=M, params={"q": "' OR 1=1 --"}).json()["messages"] == [],
      "arama SQL enjeksiyonuyla başka kayıt döndürmüyor")
mallory.delete(API + f"/keys/{full_a['id']}")
check(requests.get(API + "/me", headers=A).ok, "başkasının anahtarını iptal edemiyor")
check(mallory.get(API + "/users").status_code == 403 and
      mallory.post(API + "/users", json={"username": "x2", "password": "xxxxxxxx1"}).status_code == 403,
      "yönetici olmayan kullanıcı yönetemiyor")
r = admin.get(API + "/stats").json()["total"]
check(r >= 1, "yönetici kendi verisini görüyor (kontrol)")

sec("F. İzin kapsamları (salt okuma anahtarı)")
denied = [("PATCH", f"/messages/{MID}", {"seen": True}), ("POST", f"/messages/{MID}/move", {"folder": "INBOX"}),
          ("DELETE", f"/messages/{MID}", None), ("POST", "/sync", None), ("POST", f"/accounts/{acc['ali']}/sync", None),
          ("POST", "/send", {"account_id": acc["ali"], "to": ["x@test.local"], "subject": "x", "text": "y"}),
          ("POST", f"/messages/{MID}/reply", {"text": "x"}), ("POST", "/accounts", {"preset": "gmail", "email": "a@b.co", "password": "x"}),
          ("PATCH", f"/accounts/{acc['ali']}", {"enabled": False}), ("DELETE", f"/accounts/{acc['ali']}", None)]
bad = [f"{m} {p} -> {r.status_code}" for m, p, b in denied
       if (r := requests.request(m, API + p, headers=R, json=b)).status_code != 403]
check(not bad, f"{len(denied)} yazma ucu salt-okuma anahtarına kapalı" + (f" ({bad})" if bad else ""))
session_only = [("GET", "/keys"), ("POST", "/keys"), ("GET", "/settings"), ("PATCH", "/settings"),
                ("POST", "/telegram/pair"), ("GET", "/users"), ("POST", "/me/password"), ("POST", "/auth/logout")]
bad = [f"{m} {p} -> {r.status_code}" for m, p in session_only
       if (r := requests.request(m, API + p, headers=A, json={"name": "x", "scopes": ["read"]})).status_code != 403]
check(not bad, "tam yetkili anahtar bile anahtar/ayar/kullanıcı yönetemiyor (yalnızca panel)" + (f" ({bad})" if bad else ""))

sec("G. Enjeksiyon")
crlf_folder = requests.post(API + f"/messages/{MID}/move", headers=A, json={"folder": "INBOX\r\nA1 DELETE INBOX"})
check(crlf_folder.status_code == 422, "klasör adında satır sonu (IMAP komut enjeksiyonu) reddedildi")
r = requests.post(API + "/send", headers=A, json={"account_id": acc["ali"], "to": ["veli@test.local"],
                                                  "subject": "x\r\nBcc: kurban@test.local", "text": "y"})
check(r.status_code == 422, "konuda satır sonu (başlık enjeksiyonu) reddedildi")
r = requests.post(API + "/send", headers=A, json={"account_id": acc["ali"], "to": ["veli@test.local\r\nBcc: x@y.z"],
                                                  "subject": "x", "text": "y"})
check(r.status_code == 422, "alıcıda satır sonu reddedildi")
weird = [requests.get(API + "/messages", headers=A, params=p).status_code for p in
         ({"folder": "INBOX' --"}, {"since": "2026' OR '1'='1"}, {"cursor": "x|1 OR 1=1"}, {"q": "%' UNION SELECT 1--"})]
check(all(c in (200, 400) for c in weird), f"SQL deneme parametreleri 500 vermiyor ({weird})")
check(requests.post(API + "/accounts", headers=A, json={"preset": "custom", "email": "a@b.co", "password": "x",
                                                        "folders": ["INBOX\nX"]}).status_code == 422,
      "hesap eklerken klasör adında satır sonu reddedildi")

sec("H. XSS ve ek dosyalar")
full = requests.get(API + f"/messages/{MID}", headers=A).json()
check("<img" in full["subject"], "API ham veriyi döndürüyor (gösterim tarafı kaçırmalı)")
root = requests.get(BASE + "/")
csp = root.headers.get("content-security-policy", "")
check("script-src 'self'" in csp and "unsafe-inline" not in csp.split("script-src")[1].split(";")[0],
      "panel CSP: yalnızca kendi betikleri, satır içi betik yok")
att = requests.get(API + f"/messages/{MID}/attachments/0", headers=A)
check(att.headers.get("content-type", "").startswith("application/octet-stream")
      and "attachment" in att.headers.get("content-disposition", "")
      and "sandbox" in att.headers.get("content-security-policy", "")
      and att.headers.get("x-content-type-options") == "nosniff",
      "HTML ek tarayıcıda çalıştırılamıyor (octet-stream + attachment + sandbox + nosniff)")

sec("I. Güvenlik başlıkları")
for path in ("/", "/api/v1/setup", "/healthz"):
    h = requests.get(BASE + path).headers
    check(h.get("x-frame-options") == "DENY" and h.get("x-content-type-options") == "nosniff"
          and "frame-ancestors 'none'" in h.get("content-security-policy", "") and h.get("referrer-policy") == "no-referrer",
          f"{path}: X-Frame-Options, nosniff, CSP frame-ancestors, Referrer-Policy")
check("server" not in {k.lower() for k in root.headers}, "sunucu yazılımı/sürümü başlıkta yok")
check(requests.get(API + "/me", headers=A).headers.get("cache-control") == "no-store", "API cevapları önbelleğe alınmıyor")
check("cdn.jsdelivr.net" in requests.get(BASE + "/docs").headers.get("content-security-policy", ""),
      "/docs kendi CSP'siyle çalışıyor")

sec("J. Dosya yolu aşma")
probes = ["/..%2f..%2fapp/config.py", "/%2e%2e/%2e%2e/srv/app/config.py", "/app.js/../../requirements.txt",
          "/..\\..\\app\\config.py", "/%2e%2e%2fsecret.key", "/../data/secret.key", "/.env"]
leak = [p for p in probes if any(s in requests.get(BASE + p).text for s in ("MAILOKUYAN_SECRET_KEY", "fastapi>=", "gAAAA"))]
check(not leak, f"{len(probes)} yol aşma denemesi kaynak/sır döndürmedi" + (f" ({leak})" if leak else ""))

sec("K. SSRF (iç ağa erişim)")
for host in ("127.0.0.1", "169.254.169.254", "greenmail", "10.0.0.1", "[::1]", "localhost"):
    r = requests.post(API + "/accounts", headers=M, json={"preset": "custom", "email": "m@test.local", "password": "x",
                                                         "imap": {"host": host.strip("[]"), "port": 3143, "security": "none"}})
    check(r.status_code == 400 and "iç ağ" in r.json().get("detail", ""), f"yönetici olmayan kullanıcı IMAP {host} kuramaz")
for url in ("http://169.254.169.254/latest/meta-data", "http://127.0.0.1:8765/api/v1/users", "file:///etc/passwd",
            "gopher://127.0.0.1:25"):
    r = mallory.patch(API + "/settings", json={"webhook_url": url})
    check(r.status_code == 400, f"yönetici olmayan kullanıcı webhook {url.split('/')[0]}//{url.split('/')[2]} kuramaz")
check(admin.patch(API + "/settings", json={"webhook_url": "http://greenmail:9999/hook"}).ok,
      "yönetici iç ağ webhook'u tanımlayabiliyor (kendi sunucusu)")
admin.patch(API + "/settings", json={"webhook_url": ""})

sec("L. Boyut sınırı")
try:
    r = requests.post(API + "/send", headers={**A, "Content-Type": "application/json"}, data=b"x" * 40_000_000, timeout=60)
    check(r.status_code == 413, f"40 MB istek reddedildi ({r.status_code})")
except requests.RequestException as e:
    check("Connection" in type(e).__name__ or "reset" in str(e).lower(), f"40 MB istek bağlantıda kesildi ({type(e).__name__})")

sec("M. Sır sızıntısı")
settings_text = admin.get(API + "/settings").text
admin.patch(API + "/settings", json={"anthropic_api_key": "deneme-gizli-anahtar", "telegram_token": "123:gizli-token"})
settings_text = admin.get(API + "/settings").text
check("gizli" not in settings_text and '"anthropic_api_key_set":true' in settings_text.replace(" ", ""),
      "ayarlar sırları geri vermiyor, yalnızca 'kayıtlı' bilgisi")
admin.patch(API + "/settings", json={"clear": ["anthropic_api_key", "telegram_token"]})
accounts_text = requests.get(API + "/accounts", headers=A).text
check("ali-sifre" not in accounts_text and "password" not in accounts_text, "hesap listesi şifre içermiyor")
r = requests.post(API + "/accounts", headers=A, json={"preset": "custom", "email": "ali@test.local", "password": "YanlisSifre123",
                                                      "imap": {"host": "greenmail", "port": 3143, "security": "none"}})
check("YanlisSifre123" not in r.text, "hata mesajı girilen şifreyi geri yansıtmıyor")

sec("N. Veritabanında şifreleme (konteyner içinden)")
out = in_container(
    "import sqlite3,json;c=sqlite3.connect('/data/mailokuyan.db');"
    "a=[r[0] for r in c.execute('select secret from accounts')];"
    "k=[r[0] for r in c.execute('select key_hash from api_keys')];"
    "s=[r[0] for r in c.execute('select token_hash from sessions')];"
    "u=[r[0] for r in c.execute('select password_hash from users')];"
    "print(json.dumps({'acc':a,'keys':k,'sess':s,'users':u}))")
d = json.loads(out)
check(all(x.startswith("gAAAA") and "ali-sifre" not in x for x in d["acc"]), "hesap şifreleri şifreli (Fernet)")
check(full_a["key"] not in out and all(len(x) == 64 for x in d["keys"]), "API anahtarları yalnızca SHA-256 özeti olarak")
check(all(len(x) == 64 for x in d["sess"]), "oturum belirteçleri özet olarak")
check(all(x.startswith("scrypt$") for x in d["users"]) and "test-sifre-123" not in out, "kullanıcı şifreleri scrypt")
logs = subprocess.run(COMPOSE + ["logs", "mailokuyan"], capture_output=True, text=True).stdout
check(not any(s in logs for s in ("ali-sifre", "veli-sifre", full_a["key"], "test-sifre-123")),
      "günlüklerde şifre ya da anahtar yok")

sec("O. Konteyner sertleştirme")
check(in_container("import os;print(os.getuid())") == "10001", "uygulama root olmayan kullanıcıyla çalışıyor")
check(in_container("import os\ntry:\n open('/srv/x','w');print('yazdi')\nexcept OSError:print('salt-okunur')") == "salt-okunur",
      "kök dosya sistemi salt okunur")
check(in_container("import os;print(oct(os.stat('/data/secret.key').st_mode)[-3:])") == "600",
      "şifreleme anahtarı dosyası yalnızca sahibine açık (600)")

sec("P. MCP bağlayıcısı")


async def mcp_checks():
    import httpx2
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    r = requests.post(BASE + "/mcp", headers={"Authorization": "Bearer mok_sahte", "Accept": "application/json, text/event-stream"},
                      json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    check(r.status_code == 401, "MCP: sahte anahtar 401")

    async def call(key, tool, args):
        async with httpx2.AsyncClient(headers=bearer(key), timeout=60) as hc, \
                streamable_http_client(BASE + "/mcp", http_client=hc) as st, ClientSession(st[0], st[1]) as c:
            await c.initialize()
            res = await c.call_tool(tool, args)
            return res.is_error, " ".join(getattr(x, "text", "") for x in res.content)
    err, txt = await call(full_m["key"], "get_message", {"message_id": MID})
    check(err and "bulunamadı" in txt, "MCP: başka kullanıcının mailini okuyamıyor")
    err, txt = await call(read_a["key"], "delete_message", {"message_id": MID})
    check(err and "modify" in txt, "MCP: salt okuma anahtarı silemiyor")
    err, txt = await call(full_m["key"], "send_email", {"account_id": acc["ali"], "to": ["x@test.local"], "subject": "x", "text": "y"})
    check(err, "MCP: başkasının hesabından gönderemiyor")
asyncio.run(mcp_checks())

sec("Q. Kaba kuvvet ve zamanlama (en sonda: giriş sınırını tüketir)")


def timed_login(user):
    t = time.perf_counter()
    requests.post(API + "/auth/login", json={"username": user, "password": "yanlis-sifre-x"})
    return time.perf_counter() - t


known = [timed_login("testadmin") for _ in range(3)]
unknown = [timed_login("yok-boyle-biri") for _ in range(3)]
ratio = statistics.median(unknown) / statistics.median(known)
check(0.6 < ratio < 1.6, f"var olan/olmayan kullanıcı yanıt süresi benzer (oran {ratio:.2f}): kullanıcı adı tahmin edilemez")
codes = [requests.post(API + "/auth/login", headers={"X-Forwarded-For": f"203.0.113.{i}"},
                       json={"username": "testadmin", "password": "yanlis-sifre-y"}).status_code for i in range(4)]
check(codes[-1] == 429, f"8 hatalı denemeden sonra 429; sahte X-Forwarded-For sınırı atlatamıyor ({codes})")
check(requests.post(API + "/auth/login", json={"username": "testadmin", "password": "test-sifre-123"}).status_code == 429,
      "kilit süresince doğru şifre de bekletiliyor")

print(f"\n{len(passed)} geçti, {len(failed)} kaldı")
for f in failed:
    print("  KALDI:", f)
sys.exit(1 if failed else 0)
