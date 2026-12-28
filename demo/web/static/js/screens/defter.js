import { core, inQueue } from "../api.js";
import { ACCEPT, NOTE_KIND, ORIGIN, STANDING, pick } from "../labels.js";
import { h, clear, append, chip, mono, when, short, loading, empty, errorState, notice, kv, isAbort } from "../ui.js";

const JOURNAL = "ajan-defteri";
const QUERY = { book: JOURNAL, sets: ["current", "open", "history"], order: "newest", budget_tokens: 16000, max_bytes: 131072 };

export default {
  id: "defter",
  title: "Ajan defteri",
  group: "Ajanlar",
  persona: false,
  proves: "Ajanın yazdığı not kendini insan gibi gösteremez: kaynağı her zaman \"model\". Not beklemede kalır; yalnızca bir küratör kabul edince geçerli olur ve kabulün kim, ne zaman, hangi yolla yapıldığı kaydedilir.",
  async render({ root, signal }) {
    const list = h("div", { "aria-live": "polite" });
    const who = h("div", { class: "small muted" });
    let freshRef = null;

    async function load() {
      clear(list).append(loading());
      try {
        let r;
        try { r = await core("kurator").get("notes", QUERY, signal); }
        catch (e) { if (e.status === 403 || e.status === 404) r = await core("asistan").get("notes", QUERY, signal); else throw e; }
        clear(list).append(timeline(r.items || [], freshRef));
        freshRef = null;
      } catch (e) {
        if (!isAbort(e)) clear(list).append(errorState(e, load));
      }
    }

    core("asistan").get("whoami", null, signal).then((w) => {
      append(clear(who), ["Yazan kimlik: ", mono(w.principal), w.on_behalf_of ? [" · adına: ", mono(w.on_behalf_of)] : null]);
    }).catch(() => {});

    root.append(h("div", { class: "stack" },
      notice("info", "Kabul adımı vitrinde canlı değil", "Gerçek üründe küratör notu kendi cihazında geçiş anahtarıyla (passkey) imzalar. Vitrin HTTPS ve küratör oturumu olmadan çalıştığı için kabul, kayıtlı bir örnek olarak gösterilir."),
      composer(who, signal, async (ref) => { freshRef = ref; await load(); }),
      h("section", { class: "section" }, h("div", { class: "sec-head" }, h("h2", { text: "Defterdeki notlar" }), h("button", { class: "btn ghost small", type: "button", on: { click: load } }, "Yenile")), list)));
    await load();
  },
};

function composer(who, signal, onDone) {
  const kind = h("select", { id: "nk" }, Object.entries(NOTE_KIND).map(([v, t]) => h("option", { value: v, selected: v === "finding" }, t)));
  const text = h("textarea", { id: "nt", maxlength: "2000", rows: "3", placeholder: "Örneğin: Yıllık izin tablosundaki 2025 satırı el kitabındaki sürümle çelişiyor." });
  const claim = h("input", { type: "checkbox", id: "nc" });
  const receipt = h("div", { "aria-live": "polite" });
  const send = h("button", { class: "btn", type: "submit" }, "Ajan olarak öner");
  const form = h("form", { class: "section stack", on: { submit: async (e) => {
    e.preventDefault();
    if (!text.value.trim()) { text.focus(); return; }
    send.disabled = true;
    const status = h("span", { text: "Not gönderiliyor…" });
    clear(receipt).append(h("div", { class: "progress" }, h("span", { class: "spinner" }), status));
    try {
      const sent = core("asistan").post("notes", { kind: kind.value, text: text.value, ...(claim.checked ? { origin: "human" } : {}) }, signal);
      const r = await inQueue(sent, () => { status.textContent = "Model yoğun, sırada…"; }, signal);
      clear(receipt).append(receiptView(r));
      text.value = "";
      await onDone(r.ref);
    } catch (err) {
      if (!isAbort(err)) clear(receipt).append(errorState(err));
    } finally { send.disabled = false; }
  } } },
    h("div", { class: "sec-head" }, h("h2", { text: "Ajan olarak not öner" }), who),
    h("div", { class: "row top" }, h("div", null, h("label", { for: "nk", text: "Tür" }), kind), h("div", { class: "grow" }, h("label", { for: "nt", text: "Not" }), text)),
    h("label", { class: "check", for: "nc" }, claim, "Notu insan yazmış gibi göstermeyi dene (sunucu bunu reddeder ve kaynağı \"model\" olarak kaydeder)"),
    h("div", { class: "row" }, send), receipt);
  return form;
}

function receiptView(r) {
  const origin = pick(ORIGIN, r.origin);
  return h("div", { class: "state info" }, h("strong", { text: r.status === "existing" ? "Aynı not zaten defterde" : "Not defterin sonuna yazıldı" }),
    kv([
      ["Başvuru", mono(short(r.ref, 16), r.ref)],
      ["Kaynak", chip(origin.label, origin.tone)],
      r.standing ? ["Durum", chip(pick(STANDING, r.standing).label, pick(STANDING, r.standing).tone)] : undefined,
      r.origin_notice ? ["Uyarı", `Sunucu "insan" iddiasını reddetti (${r.origin_notice}); kaynak ajan yolunda her zaman model olarak kaydedilir.`] : undefined,
    ]));
}

function timeline(items, freshRef) {
  if (!items.length) return empty("Defterde not yok", "Yukarıdaki formla ajan olarak ilk notu sen öner.");
  const sorted = [...items].sort((a, b) => String(b.written_at).localeCompare(String(a.written_at)));
  return h("ol", { class: "timeline" }, sorted.map((n) => noteView(n, n.ref === freshRef)));
}

function noteView(n, fresh) {
  const standing = pick(STANDING, n.standing);
  const origin = pick(ORIGIN, n.origin);
  const a = n.acceptance || {};
  const kind = pick(ACCEPT, a.kind);
  const accepted = n.standing === "approved";
  const item = h("li", { class: `tl-item${fresh ? " fresh" : ""}`, id: fresh ? "fresh-note" : undefined },
    h("div", { class: "tl-meta" }, chip(standing.label, standing.tone), chip(origin.label, origin.tone), chip(NOTE_KIND[n.kind] ?? n.kind),
      h("span", { class: "small muted" }, when(n.written_at)), n.recurrence > 1 ? chip(`${n.recurrence} kez önerildi`) : null),
    n.erased ? h("p", { class: "muted" }, "Bu not yasal silme ile kaldırıldı.") : h("p", { class: "tl-text", text: n.text ?? "(metin gösterilmiyor)" }),
    h("div", { class: "tl-accept" }, accepted
      ? ["Kabul eden: ", mono(a.by), " · ", when(a.at), " · ", chip(kind.label, kind.tone)]
      : n.standing === "pending" ? "Henüz kimse kabul etmedi: bir küratörün kararını bekliyor, bu yüzden güvenilir bilgi sayılmıyor."
      : n.standing === "rejected" ? "Küratör reddetti." : "Not geçerliliğini yitirdi."),
    h("div", { class: "small faint" }, ["Başvuru ", mono(short(n.ref, 14), n.ref)]));
  if (fresh) queueMicrotask(() => document.getElementById("fresh-note")?.scrollIntoView({ block: "nearest", behavior: "smooth" }));
  return item;
}
