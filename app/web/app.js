"use strict";
/* MailOkuyan paneli (v2). Mail içerikleri her zaman textContent ile basılır; HTML olarak yorumlanmaz. */

const durum = { ben: null, hesaplar: [], istat: null, ayar: null, secili: null, hesapSuz: "", mailler: [],
  sonraki: null, ara: "", sayfa: "", saglayicilar: null };
const RENKLER = ["#1F4FA3", "#B8322A", "#2F7A4B", "#7A3FA0", "#A9770C", "#0F7C86", "#8A4B2A"];
const KAPSAM_AD = { read: "Okuma", modify: "Düzenleme", send: "Gönderme", accounts: "Hesap yönetimi" };
const KAPSAM_ACIKLAMA = {
  read: "Mailleri listeleme, arama, okuma, ekleri indirme, yapay zekâ özetleri ve soruları",
  modify: "Okundu/okunmadı, yıldız, klasöre taşıma, silme, eşitlemeyi başlatma",
  send: "Yeni mail gönderme ve yanıtlama",
  accounts: "Posta hesabı bağlama, değiştirme ve kaldırma",
};

// ------------------------------------------------------------------ yardımcılar
function h(etiket, oz = {}, ...cocuklar) {
  const el = document.createElement(etiket);
  for (const [k, v] of Object.entries(oz || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "html") el.innerHTML = v;          // yalnızca sabit SVG için
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of cocuklar.flat()) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}
const $ = (s, k = document) => k.querySelector(s);

async function api(yol, yontem = "GET", veri) {
  const ayar = { method: yontem, headers: { "X-MailOkuyan": "1" } };
  if (veri !== undefined) { ayar.headers["Content-Type"] = "application/json"; ayar.body = JSON.stringify(veri); }
  const r = await fetch("/api/v1" + yol, ayar);
  let j = {};
  try { j = await r.json(); } catch { /* boş gövde */ }
  if (r.status === 401 && !yol.startsWith("/auth") && !yol.startsWith("/setup")) { girisEkrani(); throw new Error("Oturum kapandı"); }
  if (!r.ok) {
    let d = j.detail;
    if (Array.isArray(d)) d = d.map(x => `${(x.loc || []).slice(1).join(".")}: ${x.msg}`).join("; ");
    throw new Error(d || `İstek başarısız (${r.status})`);
  }
  return j;
}

let bildiriZaman;
function bildir(metin) {
  const b = $("#bildiri");
  b.textContent = metin;
  b.classList.add("gorunur");
  clearTimeout(bildiriZaman);
  bildiriZaman = setTimeout(() => b.classList.remove("gorunur"), 3600);
}
function renk(ad) { let s = 0; for (const c of ad) s = (s * 31 + c.charCodeAt(0)) >>> 0; return RENKLER[s % RENKLER.length]; }
function basHarf(ad) {
  const p = ad.split(/[-_.@ ]+/).filter(Boolean);
  return ((p[0]?.[0] || "?") + (p[1]?.[0] || p[0]?.[1] || "")).toUpperCase();
}
function damga(ad, boyut = "") {
  return h("span", { class: `damga ${boyut}`, style: `--hesap-renk:${renk(ad)}`, title: ad, "aria-hidden": "true" }, basHarf(ad));
}
const hesapAd = id => durum.hesaplar.find(a => a.id === id)?.name || "?";
function zaman(iso, uzun = false) {
  if (!iso) return "";
  const d = new Date(iso), b = new Date();
  if (uzun) return d.toLocaleString("tr-TR", { dateStyle: "long", timeStyle: "short" });
  const saat = d.toLocaleTimeString("tr-TR", { hour: "2-digit", minute: "2-digit" });
  if (d.toDateString() === b.toDateString()) return saat;
  const dun = new Date(b); dun.setDate(b.getDate() - 1);
  if (d.toDateString() === dun.toDateString()) return "Dün " + saat;
  return d.toLocaleDateString("tr-TR", { day: "numeric", month: "short" });
}
function kisaKimden(k) { if (!k) return "?"; const m = k.match(/^\s*"?([^"<]+?)"?\s*</); return m ? m[1] : k.replace(/[<>]/g, ""); }
function boyut(n) { if (n == null) return ""; return n < 1024 ? `${n} B` : n < 1048576 ? `${Math.round(n / 1024)} KB` : `${(n / 1048576).toFixed(1)} MB`; }
function bekle(dugme, is) {
  return async (...a) => {
    const eski = dugme.textContent; dugme.disabled = true;
    try { return await is(...a); } finally { dugme.disabled = false; if (dugme.isConnected && dugme.textContent !== eski && !dugme.dataset.kalici) dugme.textContent = eski; }
  };
}
function alan(etiket, girdi, ipucu) {
  const id = "a" + Math.random().toString(36).slice(2, 8);
  girdi.id = id;
  return h("div", { class: "alan" }, h("label", { for: id }, etiket), girdi, ipucu ? h("span", { class: "ipucu" }, ipucu) : null);
}
function hataKutu(e) { return h("div", { class: "hata-kutu", role: "alert" }, h("strong", {}, e.message)); }
const IKON = {
  ara: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6"><circle cx="7" cy="7" r="4.8"/><path d="m10.6 10.6 3.4 3.4" stroke-linecap="round"/></svg>',
  yenile: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M13.5 8a5.5 5.5 0 1 1-1.6-3.9"/><path d="M13.6 2.5v2.8h-2.8"/></svg>',
  kapat: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="m4 4 8 8M12 4l-8 8"/></svg>',
  logo: '<svg viewBox="0 0 32 32" aria-hidden="true"><circle cx="16" cy="16" r="13" fill="none" stroke="currentColor" stroke-width="2.4" stroke-dasharray="4 2.4"/><path d="M9 12h14v9H9z M9 12l7 5 7-5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/></svg>',
};

// ------------------------------------------------------------------ kurulum ve giriş
function karsilama(govde) {
  $("#uygulama").hidden = true;
  const k = $("#karsilama");
  k.hidden = false;
  k.className = "karsilama";
  k.replaceChildren(govde);
  govde.querySelector("input")?.focus();
}

function kurulumEkrani() {
  const kod = h("input", { autocomplete: "off", required: true, style: "text-transform:uppercase" });
  const ad = h("input", { autocomplete: "username", required: true, minlength: 2 });
  const sifre = h("input", { type: "password", autocomplete: "new-password", required: true, minlength: 8 });
  const d = h("button", { class: "dugme ana", type: "submit" }, "Yönetici hesabını oluştur");
  const f = h("form", {}, h("div", { class: "marka", html: IKON.logo + "<span>MailOkuyan</span>" }),
    h("h1", {}, "İlk kurulum"),
    h("p", {}, "Sunucu ilk açıldığında günlüğe tek kullanımlık bir kurulum kodu yazdı. Docker'da görmek için: docker compose logs mailokuyan"),
    alan("Kurulum kodu", kod), alan("Kullanıcı adı", ad), alan("Şifre", sifre, "En az 8 karakter."), d);
  f.addEventListener("submit", e => {
    e.preventDefault();
    bekle(d, async () => {
      f.querySelector(".hata-kutu")?.remove();
      try { await api("/setup", "POST", { code: kod.value.trim(), username: ad.value.trim(), password: sifre.value }); baslat(); }
      catch (er) { d.before(hataKutu(er)); }
    })();
  });
  karsilama(f);
}

function girisEkrani() {
  const ad = h("input", { autocomplete: "username", required: true });
  const sifre = h("input", { type: "password", autocomplete: "current-password", required: true });
  const d = h("button", { class: "dugme ana", type: "submit" }, "Giriş yap");
  const f = h("form", {}, h("div", { class: "marka", html: IKON.logo + "<span>MailOkuyan</span>" }),
    h("h1", {}, "Giriş"), alan("Kullanıcı adı", ad), alan("Şifre", sifre), d);
  f.addEventListener("submit", e => {
    e.preventDefault();
    bekle(d, async () => {
      f.querySelector(".hata-kutu")?.remove();
      try { await api("/auth/login", "POST", { username: ad.value.trim(), password: sifre.value }); baslat(); }
      catch (er) { d.before(hataKutu(er)); }
    })();
  });
  karsilama(f);
}

// ------------------------------------------------------------------ genel durum
async function durumYenile() {
  [durum.hesaplar, durum.istat] = await Promise.all([api("/accounts"), api("/stats")]);
  $("#okunmamis-sayi").textContent = durum.istat.unread || "";
  $("#damgalar").replaceChildren(...durum.hesaplar.map(a => h("button", {
    class: "damga-satir", "aria-pressed": String(durum.hesapSuz === a.id),
    title: a.error ? `Sorun: ${a.error}` : `${a.email} hesabındaki mailleri göster`,
    onclick: () => { durum.hesapSuz = durum.hesapSuz === a.id ? "" : a.id; location.hash = "#/gelen"; yonlendir(true); },
  }, damga(a.name, "kucuk"), h("span", { class: "ad" }, a.name), a.error && a.enabled ? h("span", { class: "uyari", "aria-label": "bağlantı sorunu" }) : null)));
  const cikis = h("button", { class: "dugme sade", onclick: async () => { await api("/auth/logout", "POST"); location.hash = ""; location.reload(); } }, "Çıkış");
  $("#servis-durumu").replaceChildren(
    h("div", { class: "durum" }, h("span", { class: "nokta" + (durum.istat.telegram ? " acik" : "") }), durum.istat.telegram ? "Telegram bağlı" : "Telegram bağlı değil"),
    h("div", { class: "durum" }, h("span", { class: "nokta" + (durum.istat.ai ? " acik" : "") }), durum.istat.ai ? "Yapay zekâ açık" : "Yapay zekâ kapalı"),
    h("div", { class: "kullanici" }, h("span", {}, h("strong", {}, durum.ben.username)), cikis));
}

// ------------------------------------------------------------------ gelen kutusu
async function gelenKutusu(onemli) {
  const kok = h("div", { class: "posta" });
  const aramaGirdi = h("input", { type: "search", placeholder: "Gönderen, konu ya da içerikte ara", value: durum.ara, "aria-label": "Maillerde ara" });
  let gecikme;
  aramaGirdi.addEventListener("input", () => { clearTimeout(gecikme); gecikme = setTimeout(() => { durum.ara = aramaGirdi.value; listeYukle(); }, 250); });
  const yenile = h("button", { class: "dugme", title: "Yeni mail kontrolü yap", "aria-label": "Yenile", html: IKON.yenile });
  yenile.addEventListener("click", bekle(yenile, async () => {
    await api("/sync", "POST"); bildir("Kontrol başladı; yeni mailler birkaç saniye içinde listeye düşer.");
    setTimeout(listeYukle, 6000);
  }));
  const yaz = h("button", { class: "dugme ana", onclick: () => yazmaCekmecesi() }, "Yeni mail");
  const liste = h("ul", { class: "liste", role: "listbox", "aria-label": "Mailler" });
  const okuma = h("section", { class: "okuma", "aria-label": "Mail" });
  kok.append(h("div", { class: "liste-kolon" },
    h("div", { class: "liste-ust" }, h("label", { class: "arama", html: IKON.ara }, aramaGirdi), yenile, durum.hesaplar.length ? yaz : null), liste), okuma);

  async function listeYukle(devam = false) {
    const p = new URLSearchParams({ limit: 50 });
    if (durum.hesapSuz) p.set("account_id", durum.hesapSuz);
    if (onemli) p.set("important", "true");
    if (durum.ara) p.set("q", durum.ara);
    if (devam && durum.sonraki) p.set("cursor", durum.sonraki);
    const r = await api("/messages?" + p);
    durum.mailler = devam ? durum.mailler.concat(r.messages) : r.messages;
    durum.sonraki = r.next_cursor;
    listeCiz();
  }

  function listeCiz() {
    if (!durum.mailler.length) {
      liste.replaceChildren(!durum.hesaplar.length ? h("li", { style: "height:100%" }, bosHesap()) :
        h("li", { class: "bos" }, h("div", {}, h("p", {}, durum.ara ? `“${durum.ara}” geçen mail yok.` : onemli ? "Önemli ya da iş gerektiren mail yok." : "Henüz mail yok."))));
      return;
    }
    liste.replaceChildren(...durum.mailler.map(m => {
      const sinif = ["mail-ogesi", m.importance === "high" ? "yuksek" : (m.action ? "normal-is" : ""), m.seen ? "" : "okunmamis"].join(" ");
      const li = h("li", { class: sinif, role: "option", tabindex: "0", "aria-selected": String(durum.secili === m.id) },
        damga(hesapAd(m.account_id), "kucuk"),
        h("span", { class: "kimden" }, m.flagged ? h("span", { class: "yildiz", "aria-label": "yıldızlı" }, "★ ") : null, kisaKimden(m.sender)),
        h("span", { class: "zaman" }, zaman(m.date)),
        h("span", { class: "konu" }, m.subject),
        h("span", { class: "onizleme" + (m.summary ? " ai" : "") }, m.summary || m.preview));
      const ac = () => mailAc(m.id);
      li.addEventListener("click", ac);
      li.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); ac(); } });
      return li;
    }));
    if (durum.sonraki) {
      const d = h("button", { class: "dugme daha" }, "Daha eski mailleri göster");
      d.addEventListener("click", bekle(d, () => listeYukle(true)));
      liste.append(h("li", {}, d));
    }
  }

  async function mailAc(id) {
    durum.secili = id;
    liste.querySelectorAll(".mail-ogesi").forEach((el, i) => el.setAttribute("aria-selected", String(durum.mailler[i]?.id === id)));
    kok.classList.add("okunuyor");
    try { okumaCiz(await api(`/messages/${id}`)); } catch (e) { bildir(e.message); }
  }

  function guncelle(m) {
    const i = durum.mailler.findIndex(x => x.id === m.id);
    if (i >= 0) durum.mailler[i] = { ...durum.mailler[i], ...m };
    listeCiz();
  }

  function okumaCiz(m) {
    const geri = h("button", { class: "dugme sade geri" }, "Listeye dön");
    geri.addEventListener("click", () => kok.classList.remove("okunuyor"));
    const islem = (etiket, is) => { const d = h("button", { class: "dugme" }, etiket); d.addEventListener("click", bekle(d, async () => { try { await is(); } catch (e) { bildir(e.message); } })); return d; };
    const okundu = islem(m.seen ? "Okunmadı yap" : "Okundu yap", async () => {
      const r = await api(`/messages/${m.id}`, "PATCH", { seen: !m.seen }); guncelle(r); okumaCiz({ ...m, ...r }); });
    const yildiz = islem(m.flagged ? "Yıldızı kaldır" : "Yıldızla", async () => {
      const r = await api(`/messages/${m.id}`, "PATCH", { flagged: !m.flagged }); guncelle(r); okumaCiz({ ...m, ...r }); });
    const yanitla = h("button", { class: "dugme", onclick: () => yazmaCekmecesi({ yanit: m }) }, "Yanıtla");
    const tasi = h("select", { "aria-label": "Klasöre taşı" }, h("option", { value: "" }, "Taşı…"));
    tasi.addEventListener("focus", async () => {
      if (tasi.options.length > 1) return;
      try {
        const k = await api(`/accounts/${m.account_id}/folders`);
        k.filter(f => f.name !== m.folder).forEach(f => tasi.append(h("option", { value: f.name }, f.name)));
      } catch (e) { bildir(e.message); }
    }, { once: true });
    tasi.addEventListener("change", async () => {
      if (!tasi.value) return;
      try { await api(`/messages/${m.id}/move`, "POST", { folder: tasi.value }); bildir(`“${tasi.value}” klasörüne taşındı.`); await listeYukle(); }
      catch (e) { bildir(e.message); tasi.value = ""; }
    });
    const sil = islem("Sil", async () => {
      if (!confirm("Bu mail çöp kutusuna taşınsın mı?")) return;
      await api(`/messages/${m.id}`, "DELETE"); bildir("Çöp kutusuna taşındı."); durum.secili = null;
      okuma.replaceChildren(h("div", { class: "bos" }, h("div", {}, h("p", {}, "Mail silindi.")))); kok.classList.remove("okunuyor"); await listeYukle();
    });
    sil.classList.add("tehlike");

    let inceleme;
    if (m.summary) {
      inceleme = h("div", { class: "inceleme" + (m.importance === "high" ? " yuksek" : "") },
        h("p", {}, m.summary),
        m.suspicious ? h("p", { class: "yapilacak" }, "Şüpheli olabilir: linklere tıklamayın, bilgi vermeyin.") : null,
        m.action ? h("p", { class: "yapilacak" }, "Yapılacak: " + m.action) : null,
        h("p", { class: "kim-yazdi" }, "Yapay zekâ özeti"));
    } else if (durum.istat?.ai) {
      const d = h("button", { class: "dugme" }, "Yapay zekâ ile incele");
      d.addEventListener("click", bekle(d, async () => {
        d.textContent = "İnceleniyor…";
        try { const r = await api(`/messages/${m.id}/analyze`, "POST"); guncelle(r); okumaCiz({ ...m, ...r }); } catch (e) { bildir(e.message); }
      }));
      inceleme = h("div", { style: "margin-top:18px" }, d);
    }
    const ekler = m.attachments.length ? h("div", { class: "ekler" }, "Ekler: ",
      ...m.attachments.flatMap((a, i) => [i ? ", " : "", h("a", { href: `/api/v1/messages/${m.id}/attachments/${a.index}` }, a.filename), ` (${boyut(a.size)})`])) : null;
    okuma.replaceChildren(h("article", { class: "okuma-ic" },
      geri,
      h("div", { class: "arac-cubugu" }, yanitla, okundu, yildiz, tasi, sil),
      h("h1", {}, m.subject),
      h("div", { class: "gonderen" },
        damga(hesapAd(m.account_id), "buyuk"),
        h("span", { class: "kim" }, m.sender),
        h("span", { class: "kime" }, `${hesapAd(m.account_id)} hesabı, ${m.folder} klasörü${m.recipients ? ", alıcı: " + m.recipients.slice(0, 120) : ""}`),
        h("span", { class: "zaman" }, zaman(m.date, true))),
      ekler, inceleme,
      h("div", { class: "govde" }, m.body_text || "(Bu mailin metin içeriği yok.)")));
    okuma.scrollTop = 0;
  }

  okuma.append(durum.hesaplar.length ? h("div", { class: "bos" }, h("div", {}, h("p", {}, "Okumak için soldan bir mail seçin."))) : bosHesap());
  await listeYukle();
  if (durum.secili && durum.mailler.some(m => m.id === durum.secili)) mailAc(durum.secili);
  kok._yenile = () => { if (!durum.ara && !liste.scrollTop) listeYukle(); };
  return kok;
}

function bosHesap() {
  return h("div", { class: "bos" }, h("div", {},
    damga("posta", "buyuk"),
    h("h2", {}, "Henüz bağlı hesap yok"),
    h("p", {}, "Gmail, Outlook, Yandex ya da kendi sunucunuzdaki posta kutusunu bağlayın."),
    h("button", { class: "dugme ana", onclick: () => hesapBagla() }, "Hesap bağla")));
}

// ------------------------------------------------------------------ çekmece
let outlookSayac = null;
function cekmeceAc(baslik, govde) {
  const c = $("#cekmece"), ic = c.firstElementChild;
  const kapat = h("button", { class: "dugme sade", "aria-label": "Kapat", html: IKON.kapat });
  kapat.addEventListener("click", cekmeceKapat);
  ic.replaceChildren(h("div", { class: "cekmece-bas" }, h("h2", { id: "cekmece-baslik" }, baslik), kapat), govde);
  c.classList.add("acik"); c.setAttribute("aria-hidden", "false");
  c._onceki = document.activeElement;
  setTimeout(() => (ic.querySelector("input:not([type=hidden]), textarea, button.saglayici") || kapat).focus(), 50);
}
function cekmeceKapat() {
  const c = $("#cekmece");
  if (!c.classList.contains("acik")) return;
  c.classList.remove("acik"); c.setAttribute("aria-hidden", "true");
  clearInterval(outlookSayac);
  c._onceki?.focus?.();
}
document.addEventListener("keydown", e => {
  const c = $("#cekmece");
  if (!c.classList.contains("acik")) return;
  if (e.key === "Escape") cekmeceKapat();
  if (e.key === "Tab") {
    const o = [...c.querySelectorAll("button, input, select, textarea, a[href], summary")].filter(x => !x.disabled && x.offsetParent);
    if (!o.length) return;
    if (e.shiftKey && document.activeElement === o[0]) { e.preventDefault(); o.at(-1).focus(); }
    else if (!e.shiftKey && document.activeElement === o.at(-1)) { e.preventDefault(); o[0].focus(); }
  }
});
$("#cekmece").addEventListener("click", e => { if (e.target.id === "cekmece") cekmeceKapat(); });

// ------------------------------------------------------------------ yazma / yanıtlama
function yazmaCekmecesi({ yanit } = {}) {
  const hesap = h("select", {}, ...durum.hesaplar.filter(a => a.can_send).map(a => h("option", { value: a.id, selected: yanit && a.id === yanit.account_id ? true : null }, `${a.name} (${a.email})`)));
  const kime = h("input", { type: "text", placeholder: "ornek@alan.com, ikinci@alan.com" });
  const bilgi = h("input", { type: "text" });
  const konu = h("input", { type: "text" });
  const metin = h("textarea", { rows: 12, required: true });
  const hepsi = h("input", { type: "checkbox" });
  const d = h("button", { class: "dugme ana", type: "submit" }, yanit ? "Yanıtı gönder" : "Gönder");
  const ayir = s => s.split(/[,;\s]+/).map(x => x.trim()).filter(Boolean);
  const f = h("form", {},
    yanit ? h("p", { style: "margin-top:0;color:var(--soluk)" }, `Yanıtlanan: ${yanit.subject} (${kisaKimden(yanit.sender)})`) : null,
    yanit ? null : alan("Gönderen hesap", hesap),
    yanit ? null : alan("Kime", kime, "Birden çok adresi virgülle ayırın."),
    yanit ? null : alan("Bilgi (Cc)", bilgi),
    yanit ? null : alan("Konu", konu),
    alan("Mesaj", metin),
    yanit ? h("label", { class: "kutucuk" }, hepsi, "Tümünü yanıtla (diğer alıcılar da görsün)") : null,
    h("div", { class: "form-alt" }, d));
  f.addEventListener("submit", e => {
    e.preventDefault();
    bekle(d, async () => {
      f.querySelector(".hata-kutu")?.remove();
      d.textContent = "Gönderiliyor…";
      try {
        if (yanit) await api(`/messages/${yanit.id}/reply`, "POST", { text: metin.value, reply_all: hepsi.checked });
        else await api("/send", "POST", { account_id: Number(hesap.value), to: ayir(kime.value), cc: ayir(bilgi.value), subject: konu.value, text: metin.value });
        cekmeceKapat(); bildir("Gönderildi.");
      } catch (er) { f.prepend(hataKutu(er)); }
    })();
  });
  if (!yanit && !hesap.options.length) { bildir("Gönderebilen bir hesap yok: hesapta SMTP tanımlı olmalı."); return; }
  cekmeceAc(yanit ? "Yanıtla" : "Yeni mail", f);
}

// ------------------------------------------------------------------ hesaplar
async function hesaplarSayfasi() {
  const bolum = h("section", { class: "bolum" });
  if (!durum.hesaplar.length) bolum.append(h("p", { class: "aciklama", style: "margin:0" }, "Bağlı hesap yok. Başlamak için bir hesap bağlayın."));
  for (const a of durum.hesaplar) {
    const islem = (etiket, is, sinif = "dugme") => { const d = h("button", { class: sinif }, etiket); d.addEventListener("click", bekle(d, async () => { try { await is(); } catch (e) { bildir(`${a.name}: ${e.message}`); } })); return d; };
    const dene = islem("Bağlantıyı dene", async () => {
      const r = await api(`/accounts/${a.id}/test`, "POST");
      bildir(`${a.name}: bağlantı çalışıyor${r.inbox_count != null ? `, gelen kutusunda ${r.inbox_count} mail` : ""}.`);
    });
    const esitle = islem("Şimdi eşitle", async () => { await api(`/accounts/${a.id}/sync`, "POST"); bildir(`${a.name} eşitleniyor.`); });
    const duraklat = islem(a.enabled ? "Duraklat" : "Sürdür", async () => { await api(`/accounts/${a.id}`, "PATCH", { enabled: !a.enabled }); await yonlendir(true); });
    const kaldir = islem("Kaldır", async () => {
      if (!confirm(`${a.name} (${a.email}) kaldırılsın mı?\nKayıtlı şifresi ve bu panelde arşivlenmiş ${a.message_count} mail silinir. Posta kutunuzdaki maillere dokunulmaz.`)) return;
      await api(`/accounts/${a.id}`, "DELETE"); bildir(`${a.name} kaldırıldı.`);
      if (durum.hesapSuz === a.id) durum.hesapSuz = "";
      await yonlendir(true);
    }, "dugme tehlike");
    const durumMetni = !a.enabled ? "Duraklatıldı" : a.last_sync ? `Son kontrol ${zaman(a.last_sync)}, arşivde ${a.message_count} mail` : "İlk kontrol bekleniyor";
    bolum.append(h("div", { class: "hesap-satir" },
      damga(a.name, "buyuk"),
      h("div", {}, h("div", { class: "ad" }, a.name),
        h("div", { class: "alt" }, `${a.email}, ${a.preset || a.provider}, izlenen klasörler: ${a.folders.join(", ")}`),
        h("div", { class: "alt" }, durumMetni + (a.can_send ? "" : ". Gönderme kapalı (SMTP yok).")),
        a.error && a.enabled ? h("div", { class: "hata" }, "Okunamıyor: " + a.error) : null),
      h("div", { class: "islemler" }, dene, esitle, duraklat, kaldir)));
  }
  return h("div", { class: "sayfa" },
    h("h1", {}, "Hesaplar"),
    h("p", { class: "aciklama" }, "Bağladığınız her posta kutusu burada. Şifreler sunucuda şifrelenmiş olarak saklanır."),
    h("div", { style: "margin-bottom:16px" }, h("button", { class: "dugme ana", onclick: () => hesapBagla() }, "Hesap bağla")),
    bolum);
}

async function hesapBagla(secim = "gmail") {
  if (!durum.saglayicilar) durum.saglayicilar = await api("/providers");
  const sec = h("div", { class: "saglayicilar cok", role: "group", "aria-label": "Sağlayıcı" });
  const form = h("div");
  function goster(id) {
    clearInterval(outlookSayac);
    sec.querySelectorAll(".saglayici").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.id === id)));
    const p = durum.saglayicilar.find(x => x.id === id);
    form.replaceChildren(p.kind === "outlook" ? outlookFormu(p) : imapFormu(p));
  }
  for (const p of durum.saglayicilar) {
    sec.append(h("button", { class: "saglayici", "data-id": p.id, "aria-pressed": "false", onclick: () => goster(p.id) }, h("strong", {}, p.name)));
  }
  cekmeceAc("Hesap bağla", h("div", {}, sec, form));
  goster(secim);
}

function sunucuAlanlari(baslik, s) {
  const host = h("input", { type: "text", value: s?.host || "" });
  const port = h("input", { type: "number", value: s?.port || "" });
  const guv = h("select", {}, ...[["ssl", "SSL/TLS"], ["starttls", "STARTTLS"], ["none", "Şifrelemesiz"]].map(([v, t]) => h("option", { value: v, selected: s?.security === v ? true : null }, t)));
  const kutu = h("div", {}, h("h3", { style: "font-size:14px;margin:6px 0 10px" }, baslik), alan("Sunucu", host),
    h("div", { class: "yan-yana" }, alan("Güvenlik", guv), alan("Port", port)));
  kutu.deger = () => ({ host: host.value.trim(), port: port.value ? Number(port.value) : null, security: guv.value });
  return kutu;
}

function imapFormu(p) {
  const ozel = p.id === "custom";
  const adres = h("input", { type: "email", autocomplete: "off", required: true, placeholder: "ornek@alan.com" });
  const sifre = h("input", { type: "password", autocomplete: "new-password", required: true });
  const kullanici = h("input", { type: "text", autocomplete: "off", placeholder: "Boşsa e-posta adresi" });
  const ad = h("input", { type: "text", placeholder: "Boşsa adresten üretilir" });
  const gorunen = h("input", { type: "text", placeholder: "Ör. Ayşe Yılmaz" });
  const klasorler = h("input", { type: "text", value: "INBOX" });
  const dogrula = h("input", { type: "checkbox", checked: p.verify_tls === false ? null : true });
  const imap = sunucuAlanlari("Gelen posta (IMAP)", p.imap);
  const smtp = sunucuAlanlari("Giden posta (SMTP)", p.smtp);
  const sunucular = h("div", {}, imap, smtp, h("p", { class: "ipucu", style: "color:var(--soluk);font-size:12.5px" }, "SMTP sunucusunu boş bırakırsanız hesap yalnızca okunur, mail gönderilmez."));
  const d = h("button", { class: "dugme ana", type: "submit" }, "Bağlan ve kaydet");
  const f = h("form", {},
    p.help ? h("p", { style: "margin-top:0;color:var(--soluk)" }, p.help) : null,
    alan("E-posta adresi", adres),
    alan(p.password_label || "Şifre", sifre),
    ozel ? sunucular : null,
    h("details", { class: "gelismis" }, h("summary", {}, "Gelişmiş ayarlar"),
      alan("Kullanıcı adı", kullanici, "Sunucunuz girişte adresten farklı bir ad istiyorsa."),
      alan("Hesabın kısa adı", ad),
      alan("Gönderen adı", gorunen),
      alan("İzlenecek klasörler", klasorler, "Virgülle ayırın, ör. INBOX, Sent"),
      h("label", { class: "kutucuk" }, dogrula, "Sunucu sertifikasını doğrula"),
      ozel ? null : sunucular),
    h("div", { class: "form-alt" }, d));
  f.addEventListener("submit", e => {
    e.preventDefault();
    bekle(d, async () => {
      f.querySelector(".hata-kutu")?.remove();
      d.textContent = "Bağlanıyor…";
      try {
        const veri = { preset: p.id, email: adres.value.trim(), password: sifre.value, verify_tls: dogrula.checked,
          folders: klasorler.value.split(",").map(x => x.trim()).filter(Boolean) };
        if (kullanici.value.trim()) veri.username = kullanici.value.trim();
        if (ad.value.trim()) veri.name = ad.value.trim();
        if (gorunen.value.trim()) veri.display_name = gorunen.value.trim();
        if (ozel || f.querySelector(".gelismis").open) { veri.imap = imap.deger(); veri.smtp = smtp.deger(); }
        const r = await api("/accounts", "POST", veri);
        cekmeceKapat(); bildir(`${r.name} bağlandı; son mailler birazdan görünür.`); await yonlendir(true);
      } catch (er) { f.prepend(hataKutu(er)); }
    })();
  });
  return f;
}

function outlookFormu(p) {
  const sunucuda = durum.ayar?.server_outlook_client_id;
  const cid = h("input", { type: "text", placeholder: sunucuda ? "Sunucudaki kimlik kullanılacak" : "00000000-0000-0000-0000-000000000000", value: durum.ayar?.outlook_client_id || "", autocomplete: "off" });
  const d = h("button", { class: "dugme ana", type: "submit" }, "Microsoft ile giriş yap");
  const yardim = h("details", { class: "yardim", open: (sunucuda || durum.ayar?.outlook_client_id) ? null : true },
    h("summary", {}, "Uygulama kimliği nasıl alınır (bir kerelik, ücretsiz)"),
    h("ol", { class: "adimlar" },
      h("li", {}, h("a", { href: "https://entra.microsoft.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade", target: "_blank", rel: "noopener" }, "Entra yönetim merkezinde"), " Uygulama kayıtları > Yeni kayıt'a tıklayın."),
      h("li", {}, "Hesap türü: herhangi bir kuruluş dizinindeki hesaplar ve kişisel Microsoft hesapları. Yönlendirme adresini boş bırakın."),
      h("li", {}, "Kimlik doğrulama sayfasında “Genel istemci akışlarına izin ver” = Evet."),
      h("li", {}, "API izinleri > Microsoft Graph > Temsilci: Mail.ReadWrite ve Mail.Send ekleyin."),
      h("li", {}, "Genel bakıştaki Uygulama (istemci) kimliğini aşağıya yapıştırın.")));
  const f = h("form", {}, h("p", { style: "margin-top:0;color:var(--soluk)" }, p.help), yardim, alan("Uygulama (istemci) kimliği", cid), h("div", { class: "form-alt" }, d));
  f.addEventListener("submit", e => {
    e.preventDefault();
    bekle(d, async () => {
      f.querySelector(".hata-kutu")?.remove();
      try { f.replaceWith(outlookKod(await api("/accounts/outlook/start", "POST", { client_id: cid.value.trim() || null }))); }
      catch (er) { f.prepend(hataKutu(er)); }
    })();
  });
  return f;
}

function outlookKod(r) {
  const durumSatir = h("div", { class: "bekliyor" }, h("span", { class: "donen" }), "Girişinizi bekliyorum…");
  const kopyala = h("button", { class: "dugme", type: "button" }, "Kodu kopyala");
  kopyala.addEventListener("click", async () => { await navigator.clipboard.writeText(r.user_code); bildir("Kod kopyalandı"); });
  const bitis = Date.now() + (r.expires_in || 900) * 1000;
  outlookSayac = setInterval(async () => {
    try {
      const d = await api(`/accounts/outlook/${r.flow_id}`);
      if (d.status === "done") { clearInterval(outlookSayac); cekmeceKapat(); bildir(`${d.email} bağlandı.`); await yonlendir(true); }
      else if (d.status === "error" || Date.now() > bitis) { clearInterval(outlookSayac); durumSatir.replaceWith(hataKutu(new Error(d.error || "Kodun süresi doldu. Yeniden deneyin."))); }
    } catch { /* sonraki turda */ }
  }, 3000);
  return h("div", {},
    h("ol", { class: "adimlar" },
      h("li", {}, h("a", { href: r.verification_uri, target: "_blank", rel: "noopener" }, r.verification_uri), " adresini açın."),
      h("li", {}, "Aşağıdaki kodu girip Microsoft hesabınızla giriş yapın ve izinleri onaylayın.")),
    h("div", { class: "kod-kutu" }, h("div", { style: "color:var(--soluk)" }, "Giriş kodu"), h("div", { class: "kod" }, r.user_code), kopyala),
    durumSatir);
}

// ------------------------------------------------------------------ API anahtarları
async function anahtarlarSayfasi() {
  const liste = await api("/keys");
  const taban = location.origin;
  const yeniAlan = h("div");
  const bolum = h("section", { class: "bolum" });
  if (!liste.length) bolum.append(h("p", { class: "aciklama", style: "margin:0" }, "Henüz anahtar yok."));
  for (const k of liste) {
    const iptal = h("button", { class: "dugme tehlike" }, "İptal et");
    iptal.addEventListener("click", bekle(iptal, async () => {
      if (!confirm(`“${k.name}” anahtarı iptal edilsin mi? Bu anahtarı kullanan ajan erişimini hemen kaybeder.`)) return;
      await api(`/keys/${k.id}`, "DELETE"); bildir("Anahtar iptal edildi."); yonlendir(true);
    }));
    bolum.append(h("div", { class: "anahtar-satir" },
      h("div", {}, h("div", { style: "font-weight:600" }, k.name),
        h("div", { class: "alt" }, `${k.prefix}…, oluşturma ${zaman(k.created_at)}, ${k.last_used_at ? "son kullanım " + zaman(k.last_used_at) : "henüz kullanılmadı"}`),
        h("div", { style: "margin-top:4px" }, ...k.scopes.map(s => h("span", { class: "etiket" + (s === "send" || s === "accounts" ? " tehlikeli" : "") }, KAPSAM_AD[s] || s)))),
      iptal));
  }
  const ad = h("input", { type: "text", placeholder: "Ör. claude-ajanim", required: true });
  const kutular = Object.keys(KAPSAM_AD).map(s => h("label", { class: "kapsam" },
    h("input", { type: "checkbox", value: s, checked: s === "read" ? true : null }), h("strong", {}, KAPSAM_AD[s]), h("span", {}, KAPSAM_ACIKLAMA[s])));
  const d = h("button", { class: "dugme ana", type: "submit" }, "Anahtar oluştur");
  const form = h("form", { class: "bolum" }, h("h2", {}, "Yeni anahtar"),
    h("p", { class: "aciklama" }, "Ajanınıza yalnızca ihtiyaç duyduğu izinleri verin. Gönderme ve hesap yönetimi izni olan bir anahtar sizin adınıza mail atabilir."),
    alan("Anahtarın adı", ad), h("div", { class: "kapsamlar" }, ...kutular), h("div", { class: "form-alt" }, d));
  form.addEventListener("submit", e => {
    e.preventDefault();
    const scopes = kutular.map(k => k.querySelector("input")).filter(i => i.checked).map(i => i.value);
    if (!scopes.length) { bildir("En az bir izin seçin."); return; }
    bekle(d, async () => {
      try {
        const r = await api("/keys", "POST", { name: ad.value.trim(), scopes });
        const kopyala = h("button", { class: "dugme ana", type: "button" }, "Kopyala");
        kopyala.addEventListener("click", async () => { await navigator.clipboard.writeText(r.key); bildir("Anahtar kopyalandı."); });
        yeniAlan.replaceChildren(h("div", { class: "yeni-anahtar", role: "status" },
          h("strong", {}, `“${r.name}” oluşturuldu. Bu anahtarı şimdi kopyalayın; bir daha gösterilmeyecek.`),
          h("code", {}, r.key), kopyala));
        ad.value = "";
        const yeni = await anahtarlarSayfasi();
        $("#icerik").replaceChildren(yeni);
        $("#icerik .sayfa > div[data-yeni]").replaceWith(yeniAlan);
      } catch (er) { bildir(er.message); }
    })();
  });
  const ornek = `curl ${taban}/api/v1/messages?unread=true \\\n  -H "Authorization: Bearer mok_..."\n\ncurl -X POST ${taban}/api/v1/messages/42/reply \\\n  -H "Authorization: Bearer mok_..." -H "Content-Type: application/json" \\\n  -d '{"text": "Teşekkürler, aldım."}'`;
  return h("div", { class: "sayfa" },
    h("h1", {}, "API anahtarları"),
    h("p", { class: "aciklama" }, "Kendi yazılımınız ya da yapay zekâ ajanınız maillerinize bu anahtarlarla erişir. Her isteğe Authorization: Bearer başlığıyla eklenir."),
    h("div", { "data-yeni": "" }),
    bolum, form,
    h("section", { class: "bolum" }, h("h2", {}, "Ajanınıza bağlama"),
      h("p", { class: "aciklama" }, "Ajanınıza API'nin adresini ve anahtarı verin. Tüm uç noktalar ve örnekler etkileşimli belgede:"),
      h("p", {}, h("a", { href: "/docs", target: "_blank", rel: "noopener" }, `${taban}/docs`), ", makine için şema: ", h("a", { href: "/openapi.json", target: "_blank", rel: "noopener" }, "/openapi.json")),
      h("pre", { class: "kod-ornek" }, ornek)),
    h("section", { class: "bolum" }, h("h2", {}, "Claude'a bağlayıcı olarak ekleme (MCP)"),
      h("p", { class: "aciklama" }, `MCP adresi: ${taban}/mcp. Kimlik doğrulama aynı API anahtarıyla yapılır; bağlayıcı yalnızca anahtara verdiğiniz izinler kadarını yapabilir.`),
      h("p", { style: "margin:0 0 6px;font-weight:600" }, "Claude Code"),
      h("pre", { class: "kod-ornek" }, `claude mcp add --transport http mailokuyan ${taban}/mcp \\\n  --header "Authorization: Bearer mok_..."`),
      h("p", { style: "margin:0 0 6px;font-weight:600" }, "claude.ai, Claude masaüstü ve mobil"),
      h("ol", { class: "adimlar" },
        h("li", {}, "Bu servisin internetten HTTPS ile açılabilmesi gerekir (alan adı + ters vekil, Cloudflare Tunnel ya da Tailscale Funnel). localhost adresini Claude'un sunucuları göremez."),
        h("li", {}, "Ayarlar > Connectors > Add custom connector'a gidin ve adres olarak https://alanadiniz/mcp girin."),
        h("li", {}, "Kimlik doğrulamada No sign-in seçin; Request headers bölümüne Authorization = Bearer mok_... ekleyin."))));
}

// ------------------------------------------------------------------ ayarlar
async function ayarlarSayfasi() {
  const a = durum.ayar = await api("/settings");
  const sir = (anahtar, etiket, yer, ipucu) => {
    const g = h("input", { type: "password", autocomplete: "new-password", placeholder: a[anahtar + "_set"] ? "Kayıtlı (değiştirmek için yenisini yazın)" : yer, "data-anahtar": anahtar });
    const el = alan(etiket, g, ipucu);
    if (a[anahtar + "_set"]) el.querySelector("label").append(" ", h("span", { class: "kayitli" }, "kayıtlı"));
    return el;
  };
  const secim = (anahtar, ops) => h("select", { "data-anahtar": anahtar }, ...ops.map(([v, t]) => h("option", { value: v, selected: String(a[anahtar] ?? "") === String(v) ? true : null }, t)));
  const metin = (anahtar, oz = {}) => h("input", { type: "text", value: a[anahtar] ?? "", "data-anahtar": anahtar, ...oz });

  const eslesme = h("div");
  const eslestir = h("button", { class: "dugme", type: "button" }, a.telegram_paired ? "Başka sohbetle eşleştir" : "Sohbeti eşleştir");
  eslestir.addEventListener("click", bekle(eslestir, async () => {
    try { const r = await api("/telegram/pair", "POST"); eslesme.replaceChildren(h("div", { class: "kod-kutu" }, h("div", { style: "color:var(--soluk)" }, "Telegram'da botunuza bu kodu yazın (10 dakika geçerli)"), h("div", { class: "kod" }, r.code))); }
    catch (e) { bildir(e.message); }
  }));
  const tgDene = h("button", { class: "dugme", type: "button" }, "Deneme mesajı gönder");
  tgDene.addEventListener("click", bekle(tgDene, async () => { try { await api("/telegram/test", "POST"); bildir("Deneme mesajı gönderildi."); } catch (e) { bildir(e.message); } }));

  const formlar = h("form", {},
    h("section", { class: "bolum" }, h("h2", {}, "Telegram"),
      h("p", { class: "aciklama" }, "BotFather'dan aldığınız bot token'ını girin, kaydedin, sonra sohbeti eşleştirin. Yeni mailler ve günlük özet oraya gelir."),
      sir("telegram_token", "Bot token'ı", "123456:ABC…"),
      h("p", { style: "margin:0 0 12px;color:var(--soluk)" }, a.telegram_paired ? "Bir Telegram sohbeti bağlı." : "Henüz bir sohbet bağlı değil."),
      h("div", { class: "form-alt" }, eslestir, tgDene), eslesme),
    h("section", { class: "bolum" }, h("h2", {}, "Yapay zekâ"),
      h("p", { class: "aciklama" }, "Claude yeni mailleri özetler, önemini ve yapılacak işi çıkarır, şüpheli mailleri işaretler. Mail içerikleri bunun için Anthropic API'sine gönderilir."),
      sir("anthropic_api_key", "Claude API anahtarı", a.server_ai_key ? "Sunucudaki anahtar kullanılıyor" : "sk-ant-…", h("span", {}, h("a", { href: "https://console.anthropic.com/settings/keys", target: "_blank", rel: "noopener" }, "console.anthropic.com"), " adresinden alınır.")),
      h("div", { class: "yan-yana" },
        alan("Model", secim("model", [["", `Sunucu varsayılanı (${a.default_model})`], ["claude-opus-5-5", "Claude Opus 5.5"], ["claude-sonnet-5-5", "Claude Sonnet 5.5"], ["claude-haiku-5-5", "Claude Haiku 5.5 (en ucuz)"]])),
        alan("Düşünme düzeyi", secim("effort", [["low", "Düşük (hızlı)"], ["medium", "Orta"], ["high", "Yüksek"]]))),
      h("label", { class: "kutucuk" }, h("input", { type: "checkbox", "data-anahtar": "ai_enabled", checked: a.ai_enabled ? true : null }), "Yeni mailleri yapay zekâ ile incele")),
    h("section", { class: "bolum" }, h("h2", {}, "Bildirimler"),
      h("div", { class: "yan-yana" },
        alan("Telegram'a hangi mailler gelsin", secim("notify_level", [["all", "Hepsi"], ["important_normal", "Reklam ve bültenler hariç"], ["important", "Yalnızca önemliler"], ["off", "Hiçbiri"]])),
        alan("Günlük özet saati", h("input", { type: "time", value: a.daily_digest_time || "", "data-anahtar": "daily_digest_time" }), "Boşsa gönderilmez.")),
      alan("Saat dilimi", metin("timezone"), "Ör. Europe/Istanbul")),
    h("section", { class: "bolum" }, h("h2", {}, "Webhook"),
      h("p", { class: "aciklama" }, "Her yeni mailde bu adrese JSON gönderilir; ajanınız beklemeden haberdar olur. Gizli anahtar girerseniz istek X-MailOkuyan-Signature başlığıyla (HMAC-SHA256) imzalanır."),
      alan("Webhook adresi", metin("webhook_url", { type: "url", placeholder: "https://ajanim.example.com/mail" })),
      sir("webhook_secret", "İmza anahtarı", "İsteğe bağlı")),
    h("section", { class: "bolum" }, h("h2", {}, "Outlook"),
      alan("Entra uygulama (istemci) kimliği", metin("outlook_client_id", { placeholder: a.server_outlook_client_id ? "Sunucudaki kimlik kullanılıyor" : "" }))),
    h("div", { class: "form-alt", style: "margin-bottom:24px" }, h("button", { class: "dugme ana", type: "submit" }, "Ayarları kaydet")));
  formlar.addEventListener("submit", async e => {
    e.preventDefault();
    const veri = {};
    formlar.querySelectorAll("[data-anahtar]").forEach(g => {
      if (g.type === "password" && !g.value) return;
      veri[g.dataset.anahtar] = g.type === "checkbox" ? g.checked : g.value;
    });
    try { await api("/settings", "PATCH", veri); bildir("Ayarlar kaydedildi."); yonlendir(true); } catch (er) { bildir(er.message); }
  });

  const eski = h("input", { type: "password", autocomplete: "current-password", required: true });
  const yeni = h("input", { type: "password", autocomplete: "new-password", required: true, minlength: 8 });
  const sifreForm = h("form", { class: "bolum" }, h("h2", {}, "Şifre"), h("div", { class: "yan-yana" }, alan("Mevcut şifre", eski), alan("Yeni şifre", yeni)),
    h("div", { class: "form-alt" }, h("button", { class: "dugme", type: "submit" }, "Şifreyi değiştir")));
  sifreForm.addEventListener("submit", async e => {
    e.preventDefault();
    try { await api("/me/password", "POST", { current: eski.value, new: yeni.value }); bildir("Şifre değiştirildi."); sifreForm.reset(); } catch (er) { bildir(er.message); }
  });

  let kullanicilar = null;
  if (durum.ben.is_admin) {
    const us = await api("/users");
    const yad = h("input", { type: "text", required: true, minlength: 2 });
    const ysifre = h("input", { type: "password", autocomplete: "new-password", required: true, minlength: 8 });
    const yonetici = h("input", { type: "checkbox" });
    const uform = h("form", {}, h("div", { class: "yan-yana" }, alan("Kullanıcı adı", yad), alan("Geçici şifre", ysifre)),
      h("label", { class: "kutucuk" }, yonetici, "Yönetici olsun"), h("div", { class: "form-alt" }, h("button", { class: "dugme", type: "submit" }, "Kullanıcı ekle")));
    uform.addEventListener("submit", async e => {
      e.preventDefault();
      try { await api("/users", "POST", { username: yad.value.trim(), password: ysifre.value, is_admin: yonetici.checked }); bildir("Kullanıcı eklendi."); yonlendir(true); } catch (er) { bildir(er.message); }
    });
    kullanicilar = h("section", { class: "bolum" }, h("h2", {}, "Kullanıcılar"),
      h("p", { class: "aciklama" }, "Her kullanıcının hesapları, mailleri ve API anahtarları birbirinden ayrıdır."),
      ...us.map(u => h("div", { class: "anahtar-satir" },
        h("div", {}, h("div", { style: "font-weight:600" }, u.username), h("div", { class: "alt" }, u.is_admin ? "Yönetici" : "Kullanıcı")),
        u.id === durum.ben.id ? h("span", { class: "alt" }, "Siz") : h("button", { class: "dugme tehlike", onclick: async () => {
          if (!confirm(`${u.username} ve tüm hesapları, mailleri silinsin mi?`)) return;
          await api(`/users/${u.id}`, "DELETE"); yonlendir(true);
        } }, "Sil"))),
      uform);
  }
  return h("div", { class: "sayfa" }, h("h1", {}, "Ayarlar"), h("p", { class: "aciklama" }, "Değişiklikler kaydettiğiniz anda geçerli olur."), formlar, sifreForm, kullanicilar);
}

// ------------------------------------------------------------------ asistan
function asistanSayfasi() {
  const ai = durum.istat.ai;
  const soru = h("textarea", { placeholder: "Örneğin: Bu hafta ödemem gereken bir fatura var mı?", disabled: ai ? null : true });
  const sor = h("button", { class: "dugme ana", type: "submit", disabled: ai ? null : true }, "Sor");
  const cevap = h("section", { class: "bolum", hidden: true });
  async function calistir(yol, veri, baslik) {
    cevap.hidden = false;
    cevap.replaceChildren(h("div", { class: "bekliyor" }, h("span", { class: "donen" }), "Mailleriniz okunuyor…"));
    try { const r = await api(yol, "POST", veri); cevap.replaceChildren(h("div", { class: "cevap-bas" }, baslik), h("div", { class: "cevap" }, r.answer)); }
    catch (e) { cevap.replaceChildren(hataKutu(e)); }
  }
  const form = h("form", { class: "bolum soru-kutu" },
    alan("Maillerinize sorun", soru, "Son 40 mailinize bakılarak cevaplanır."),
    h("div", { class: "form-alt" }, sor),
    h("div", { class: "hazir-sorular" }, ...[
      ["Son 24 saati özetle", () => calistir("/digest", { hours: 24 }, "Son 24 saatin özeti")],
      ["Son 7 günü özetle", () => calistir("/digest", { hours: 168 }, "Son 7 günün özeti")],
      ["Yapmam gerekenler", () => calistir("/ask", { question: "Cevap vermem, ödemem ya da yapmam gereken neler var? Son tarihleriyle listele." }, "Yapmanız gerekenler")],
    ].map(([t, f]) => h("button", { class: "dugme", type: "button", disabled: ai ? null : true, onclick: f }, t))));
  form.addEventListener("submit", e => { e.preventDefault(); if (soru.value.trim()) bekle(sor, () => calistir("/ask", { question: soru.value }, "Soru: " + soru.value))(); });
  return h("div", { class: "sayfa" }, h("h1", {}, "Asistan"),
    h("p", { class: "aciklama" }, ai ? "Maillerinize düz bir cümleyle soru sorun ya da hazır özetlerden birini seçin." : "Asistan için yapay zekâ açık olmalı. Ayarlar sayfasından Claude API anahtarını ekleyin."),
    ai ? null : h("p", {}, h("a", { href: "#/ayarlar" }, "Ayarlar sayfasına git")), form, cevap);
}

// ------------------------------------------------------------------ yönlendirme
let aktifGorunum = null;
async function yonlendir(zorla = false) {
  const sayfa = (location.hash.replace("#/", "") || "gelen").split("?")[0];
  if (sayfa !== durum.sayfa) cekmeceKapat();
  durum.sayfa = sayfa;
  document.querySelectorAll(".menu a").forEach(a => a.dataset.sayfa === sayfa ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
  await durumYenile();
  if (!durum.ayar) api("/settings").then(a => (durum.ayar = a)).catch(() => {});
  const ciz = { gelen: () => gelenKutusu(false), onemli: () => gelenKutusu(true), hesaplar: hesaplarSayfasi, anahtarlar: anahtarlarSayfasi,
    ayarlar: ayarlarSayfasi, asistan: asistanSayfasi }[sayfa] || (() => gelenKutusu(false));
  aktifGorunum = await ciz();
  $("#icerik").replaceChildren(aktifGorunum);
}

async function baslat() {
  try {
    const kur = await api("/setup");
    if (kur.needed) { kurulumEkrani(); return; }
    durum.ben = await api("/me");
  } catch { return; }
  $("#karsilama").hidden = true;
  $("#uygulama").hidden = false;
  yonlendir().catch(e => bildir(e.message));
}

window.addEventListener("hashchange", () => { if (durum.ben) yonlendir().catch(e => bildir(e.message)); });
baslat();
setInterval(() => {
  if (!durum.ben || document.hidden) return;
  durumYenile().then(() => { if ((durum.sayfa === "gelen" || durum.sayfa === "onemli") && aktifGorunum?._yenile) aktifGorunum._yenile(); }).catch(() => {});
}, 30000);
