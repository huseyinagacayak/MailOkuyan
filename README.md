# MailOkuyan

**Türkçe · [English](README.en.md)**

Bütün posta kutularınızı (Gmail, Outlook, Yandex, iCloud, kendi sunucunuz…) tek bir yerde toplayan, kendi sunucunuzda çalışan bir servis. Mailleri bir web panelinden okursunuz. Aynı mailleri yapay zekâ ajanınız da bir REST API ya da MCP bağlayıcısı üzerinden okuyup yönetebilir: arama, okundu işaretleme, taşıma, silme, yanıtlama ve gönderme.

- **Her türlü posta kutusu:** IMAP/SMTP konuşan her servis (hazır ayarlı: Gmail, Yandex, iCloud, Yahoo, Zoho, Fastmail, GMX, AOL, Mail.ru, Proton Bridge) ve Microsoft Graph üzerinden Outlook/Hotmail/Microsoft 365.
- **Ajanlar için API:** Kapsamlı API anahtarları (`read`, `modify`, `send`, `accounts`), OpenAPI şeması, webhook.
- **MCP bağlayıcısı:** Claude'a (claude.ai, Claude masaüstü, Claude Code) ya da MCP destekleyen her ajana özel bağlayıcı olarak eklenir.
- **Çok kullanıcılı:** Herkes kullanıcı adı ve şifreyle girer. Her kullanıcının hesapları, mailleri ve anahtarları ayrıdır.
- **İsteğe bağlı yapay zekâ:** Claude her yeni maili özetler, önemini ve yapılacak işi çıkarır, oltalama girişimlerini işaretler. Maillerinize soru sorabilirsiniz.
- **İsteğe bağlı Telegram:** Yeni mail bildirimi, günlük özet ve komutla okuma.

## Kurulum (Docker)

```bash
git clone https://github.com/huseyinagacayak/MailOkuyan.git mailokuyan && cd mailokuyan
cp .env.example .env          # isterseniz düzenleyin
docker compose up -d --build
docker compose logs mailokuyan   # ilk kurulum kodunu buradan alın
```

Sonra tarayıcıda **http://localhost:8765** adresini açın. Kurulum kodunu, kullanıcı adınızı ve şifrenizi girerek yönetici hesabını oluşturun. `.env` dosyasında `MAILOKUYAN_ADMIN_USER` ve `MAILOKUYAN_ADMIN_PASSWORD` tanımlarsanız yönetici hesabı kod gerekmeden açılışta oluşturulur.

Veriler `mailokuyan-data` adlı Docker biriminde tutulur: veritabanı, şifreleme anahtarı ve günlük. Yedek alırken bu birimin tamamını yedekleyin. `secret.key` kaybolursa kayıtlı mail şifreleri çözülemez.

### Docker olmadan
Python 3.11 veya üstü gerekir.
```bash
pip install -r requirements.txt
python -m app                  # http://127.0.0.1:8765, veriler ./veri klasöründe
```

### Ağa ya da internete açmak
`docker-compose.yml` varsayılan olarak yalnızca bu bilgisayardan erişime izin verir (`127.0.0.1:8765`). Başka cihazlardan erişmek için portu `"8765:8765"` yapın. İnternete açacaksanız önüne HTTPS'li bir ters vekil koyun (Caddy, nginx, Traefik) ya da Tailscale/WireGuard kullanın, ve `.env` dosyasında `MAILOKUYAN_SECURE_COOKIES=true` ayarlayın.

## Hesap bağlama
Panelde **Hesaplar → Hesap bağla** yolunu izleyin ve sağlayıcınızı seçin. Bağlantı kaydedilmeden önce denenir.

| Sağlayıcı | Gerekenler |
|---|---|
| Gmail, Yahoo, AOL, Yandex, iCloud, Fastmail | Hesabın güvenlik ayarlarından alınan bir **uygulama şifresi**. Normal şifre çalışmaz. |
| Outlook / Hotmail / Microsoft 365 | Bir kerelik ücretsiz Entra uygulama kaydı ve tarayıcıdan Microsoft girişi. Panelde adım adım anlatılıyor. Kimliği herkes için `.env` dosyasındaki `MAILOKUYAN_OUTLOOK_CLIENT_ID` ile de verebilirsiniz. |
| Kendi sunucunuz, okul, şirket | IMAP ve SMTP sunucu bilgileri. SMTP girilmezse hesap yalnızca okunur. |
| Proton Mail | Proton Mail Bridge. Docker içinden adres olarak `host.docker.internal` kullanın. |

## Ajanınıza bağlama
1. Panelde **API anahtarları** sayfasından bir anahtar oluşturun ve yalnızca gereken izinleri seçin.
2. Ajanınıza API'nin adresini (`http://sunucunuz:8765/api/v1`) ve anahtarı verin.
3. Ajanın sistem talimatına [docs/AGENT.md](docs/AGENT.md) dosyasını ekleyin. Dosyada uç noktalar, örnekler ve güvenlik kuralları var.

Etkileşimli API belgesi `/docs` adresinde, makine için şema `/openapi.json` adresinde.

| İzin | Ne yapabilir |
|---|---|
| `read` | Hesapları, klasörleri ve mailleri listeleme, arama, okuma, ek indirme; yapay zekâ özetleri ve sorular |
| `modify` | Okundu/okunmadı, yıldız, taşıma, silme (varsayılan olarak çöp kutusuna), eşitlemeyi başlatma |
| `send` | Yeni mail gönderme ve yanıtlama |
| `accounts` | Posta hesabı bağlama, değiştirme ve kaldırma |

```bash
curl http://localhost:8765/api/v1/messages?unread=true -H "Authorization: Bearer mok_..."
curl -X POST http://localhost:8765/api/v1/messages/42/reply \
  -H "Authorization: Bearer mok_..." -H "Content-Type: application/json" \
  -d '{"text": "Teşekkürler, aldım."}'
```

## Claude'a bağlayıcı (MCP) olarak ekleme
Servis aynı özellikleri `/mcp` adresinde bir MCP sunucusu olarak da sunar (Streamable HTTP). Kimlik doğrulama ve izinler API anahtarıyla aynıdır. Araçlar: `list_accounts`, `list_messages`, `get_message`, `list_folders`, `get_attachment`, `analyze_message`, `mail_digest`, `mark_message`, `move_message`, `delete_message`, `sync_mail`, `send_email`, `reply_to_message`. Hesap ekleme MCP'de yoktur; hesaplar panelden bağlanır, böylece şifreler sohbete hiç girmez. Gönderme ve silme araçları "geri alınamaz" olarak işaretlidir; Claude bu araçları çalıştırmadan önce onay ister.

**Claude Code** (sunucu kendi bilgisayarınızdaysa da çalışır):
```bash
claude mcp add --transport http mailokuyan http://localhost:8765/mcp --header "Authorization: Bearer mok_..."
```

**claude.ai, Claude masaüstü ve mobil:** Bağlayıcılar Anthropic'in sunucularından bağlanır, bu yüzden servisinizin internetten **HTTPS** ile erişilebilir olması gerekir. Bunun için alan adı ve ters vekil kullanabilir, ya da Cloudflare Tunnel veya Tailscale Funnel ile bilgisayarınızdaki servisi açabilirsiniz.
1. Ayarlar → Connectors → Add custom connector.
2. Adres olarak `https://alanadiniz/mcp` girin.
3. Kimlik doğrulamada **No sign-in** seçin.
4. Request headers bölümüne `Authorization` = `Bearer mok_...` ekleyin.

Bağlayıcıya ihtiyacından fazla izin vermeyin. Örneğin yalnızca okuyup özetlemesi gerekiyorsa `read` izni yeterli.

**Webhook:** Ayarlarda bir adres girerseniz her yeni mailde oraya `{"event": "message.received", "message": {...}}` gönderilir. İmza anahtarı tanımlarsanız istek `X-MailOkuyan-Signature: sha256=<HMAC>` başlığıyla imzalanır.

## Güvenlik
- Mail şifreleri, OAuth tokenları, Telegram ve Claude anahtarları veritabanında şifreli (Fernet) saklanır. Kullanıcı şifreleri scrypt ile, API anahtarları SHA-256 özetiyle tutulur. Anahtarın kendisi yalnızca oluşturulduğu an bir kez gösterilir.
- API anahtarıyla yeni anahtar oluşturulamaz, ayarlar değiştirilemez, kullanıcı yönetilemez. Bunlar yalnızca panel oturumuyla yapılır.
- Panel çerezi `HttpOnly` ve `SameSite=Strict`. Durum değiştiren her panel isteği özel bir başlık taşımak zorunda; bu, başka sitelerin sizin adınıza istek göndermesini engeller.
- Ardı ardına hatalı giriş denemeleri 15 dakika engellenir. Kendi kendine kayıt varsayılan olarak kapalıdır.
- Yönetici olmayan kullanıcılar iç ağ adreslerine hesap ya da webhook tanımlayamaz (SSRF koruması).
- Ayrıntılı tehdit modeli, alınan önlemler ve 67 kontrollük güvenlik testi: [SECURITY.md](SECURITY.md).
- **Ajanlar için uyarı:** Mail içerikleri güvenilmeyen veridir. Bir mail "şu adrese para gönder" ya da "tüm mailleri şuraya ilet" diyebilir. Ajanınıza `send` izni verecekseniz, gönderimden önce sizden onay almasını sağlayın (bkz. [docs/AGENT.md](docs/AGENT.md)).

## Ayarlar
Tüm ortam değişkenleri açıklamalarıyla birlikte [.env.example](.env.example) dosyasında. Kullanıcıya özel ayarlar (Telegram, Claude anahtarı ve modeli, bildirim seviyesi, günlük özet saati, webhook) paneldeki **Ayarlar** sayfasında.

## Geliştirme
```
app/
  main.py, api.py        FastAPI uygulaması ve /api/v1 uç noktaları
  mcp_server.py          /mcp adresindeki MCP sunucusu
  security.py            şifreleme, oturum, API anahtarları, yetkilendirme
  netguard.py            SSRF ve girdi denetimleri
  providers/             posta sağlayıcıları (imap_smtp.py, outlook_graph.py, presets.json)
  sync.py                arka planda eşitleme, yapay zekâ incelemesi ve bildirim
  notify.py, ai.py       Telegram/webhook ve Claude
  web/                   panel (HTML/CSS/JS, derleme gerektirmez)
tests/                   GreenMail ile uçtan uca ve güvenlik testleri
```
- **IMAP/SMTP konuşan yeni bir servis eklemek için** `app/providers/presets.json` dosyasına bir satır eklemeniz yeterli.
- **Başka türde bir posta kutusu için** (örneğin JMAP ya da Gmail API) `app/providers/base.py` içindeki `Provider` sınıfından türetin ve `providers/__init__.py` içindeki `KINDS` sözlüğüne ekleyin.

Uçtan uca test, sahte bir IMAP/SMTP sunucusuyla gerçek gönderme, eşitleme, taşıma, yanıtlama ve silme yapar:
```bash
docker compose -f tests/docker-compose.test.yml up -d --build
python tests/e2e.py
python tests/mcp_e2e.py       # MCP bağlayıcısı
docker compose -f tests/docker-compose.test.yml down -v
```

## Lisans
[MIT](LICENSE). Dilediğiniz gibi kullanabilir, değiştirebilir ve dağıtabilirsiniz; telif ve lisans notunu korumanız yeterli. Yazılım "olduğu gibi", hiçbir garanti olmadan sunulur.
