import { core, own, filePath } from "../api.js";
import { BASIS } from "../labels.js";
import { h, clear, chip, mono, when, short, kv, loading, empty, errorState, isAbort } from "../ui.js";

export default {
  id: "silme",
  title: "Silme kayıtları",
  group: "Kayıtlar",
  persona: false,
  proves: "Yasal silme geri dönmez ve iz bırakır: içerik gider, yerine imzalı, zincirli bir kayıt kalır. Kayıt silinen şeyin kimliğini ve özetini tutar, kendisini asla.",
  async render({ root, signal }) {
    root.append(loading());
    try {
      clear(root).append(view(await own("kayit/silmeler", null, signal), signal));
    } catch (e) {
      if (!isAbort(e)) clear(root).append(errorState(e));
    }
  },
};

const CHECK = [["link", "Bağ"], ["hash", "Özet"], ["id", "Kimlik"], ["signature", "İmza"]];

function chainBanner(chain) {
  if (!chain.records) return h("div", { class: "state empty" }, h("strong", { text: "Kayıtlı silme yok" }), "Bu veri setinde henüz yasal silme kaydı yok.");
  const ok = chain.ok;
  return h("div", { class: `state ${ok ? "info" : "error"}` },
    h("div", { class: "row" }, h("span", { class: `dot ${ok ? "ok" : "bad"}` }), h("strong", { text: ok ? "Zincir sağlam" : `Zincir bozuk (kayıt ${chain.first_bad_seq})` })),
    h("span", { text: `${chain.records} kayıt. Her kaydın önceki kayda bağı, özeti ve kimliği yeniden hesaplandı. İmzalar: ${chain.signatures === "checked" ? "doğrulandı" : chain.signatures === "partly" ? "kısmen doğrulandı" : "doğrulanamadı: kurulum anahtarı bu vitrinde yok, kayıtta imza ve anahtar parmak izi görünür"}.` }));
}

function recordView(r) {
  return h("section", { class: "section stack" },
    h("div", { class: "sec-head" }, h("h2", { class: "mono", text: short(r.id, 12) }), h("span", { class: "small muted", text: when(r.at) })),
    h("div", { class: "chips" }, chip(BASIS[r.basis] ?? r.basis, "info"), ...CHECK.map(([k, label]) => {
      const v = r.check?.[k];
      return chip(`${label}: ${v === null ? "denetlenemedi" : v ? "tamam" : "HATA"}`, v === null ? "warn" : v ? "ok" : "bad");
    })),
    kv([
      ["Emreden", mono(r.ordered_by)],
      ["Talep numarası", mono(r.request_ref)],
      ["Neler silindi (sayı)", h("span", { class: "chips" }, Object.entries(r.summary || {}).filter(([, v]) => typeof v === "number" && v !== 0).map(([k, v]) => chip(`${k}: ${v}`)))],
      ["Plan özeti", mono(short(r.summary?.plan, 16), r.summary?.plan)],
      ["Kayıt kimliği", mono(r.id)],
      ["Önceki kayıt özeti", mono(r.prev === "0".repeat(64) ? "(ilk kayıt)" : r.prev)],
      ["Bu kaydın özeti", mono(r.hash)],
      ["İmzalayan anahtar", mono(r.signer)],
      ["İmza", mono(short(r.signature, 28), r.signature)],
    ]),
    r.items?.length ? h("details", null, h("summary", { text: `Silinenler (${r.items.length}): kimlik ve özet, içerik değil` }),
      h("div", { class: "table-wrap" }, h("table", null, h("thead", null, h("tr", null, ["Tür", "Başvuru", "İçeriğin özeti"].map((t) => h("th", { text: t })))),
        h("tbody", null, r.items.map((i) => h("tr", null, h("td", null, chip(i.kind)), h("td", null, mono(short(i.ref, 22), i.ref)), h("td", null, i.sha256 ? mono(short(i.sha256, 12), i.sha256) : "—"))))))) : null);
}

function view(rec, signal) {
  const marked = rec.erased_files || [];
  const viewer = h("div", { "aria-live": "polite" });
  return h("div", { class: "stack" },
    chainBanner(rec.chain),
    h("section", { class: "section stack" }, h("h2", { text: "Silinen dosyalar" }),
      marked.length ? h("div", { class: "table-wrap" }, h("table", null,
        h("thead", null, h("tr", null, ["Kitap", "Dosya", "Durum", ""].map((t) => h("th", { text: t })))),
        h("tbody", null, marked.map((f) => h("tr", null, h("td", null, f.book, f.current ? null : h("div", { class: "small muted", text: "eski sürüm" })), h("td", null, mono(f.path)), h("td", null, chip("yasal silme: içerik yok, kayıt var", "bad"), h("div", { class: "small muted" }, "kayıt ", mono(short(f.erasure, 10), f.erasure))),
          h("td", null, h("button", { class: "btn ghost small", type: "button", on: { click: () => tryOpen(viewer, f, signal) } }, "Açmayı dene"))))))) : empty("Silinmiş dosya yok", "Silme kayıtlarının özetini taşıyan bir sürümde dosya bulunamadı."),
      viewer),
    rec.records.length ? h("div", { class: "stack" }, [...rec.records].reverse().map(recordView)) : null);
}

async function tryOpen(mount, f, signal) {
  clear(mount).append(loading());
  try {
    const text = await core("kurator").get(filePath(f.book, f.content_id, f.path), null, signal);
    clear(mount).append(h("div", { class: "viewer", text: String(text).slice(0, 4000) }));
  } catch (e) {
    if (!isAbort(e)) clear(mount).append(h("div", { class: "state info" }, h("strong", { text: "Çekirdek dosyayı vermedi" }), h("span", { text: `${e.message}${e.detail ? ` (${e.detail})` : ""}` })));
  }
}
