// The side panel: a passage with who wrote it and who accepted it.
import { core, parseHandle } from "./api.js";
import { ACCEPT, ORIGIN, CHANNEL, PERSONAL_DATA, PERSONA, pick } from "./labels.js";
import { h, clear, chip, kv, mono, when, loading, errorState, short, isAbort } from "./ui.js";

const panel = document.getElementById("panel");
const body = document.getElementById("panel-body");
const title = document.getElementById("panel-title");
let returnFocus = null;
let current = null;

document.getElementById("panel-close").addEventListener("click", closePanel);
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !panel.hidden) closePanel(); });

export function openPanel(heading, content) {
  returnFocus = document.activeElement;
  current?.abort();
  title.textContent = heading;
  clear(body).append(content);
  panel.hidden = false;
  document.getElementById("panel-close").focus();
}

export function closePanel() {
  current?.abort();
  panel.hidden = true;
  clear(body);
  returnFocus?.focus?.();
}

export function ownerRows(item) {
  if (!item) return [["Haklar", "Bu dosya için kstd.yaml yok: kitap politikası geçerli, ayrı bir hak beyanı yok."]];
  const origin = pick(ORIGIN, item.origin);
  const agent = item.software_agent && typeof item.software_agent === "object" ? `${item.software_agent.name} ${item.software_agent.version ?? ""}`.trim() : item.software_agent;
  const use = item.ai_use || {};
  return [
    ["Kim yazdı", h("span", { class: "chips" }, chip(origin.label, origin.tone), item.reviewed_by && chip(`İnceleyen: ${item.reviewed_by}`, "info"), agent && chip(`Araç: ${agent}`, "info"), item.entered_by && chip(`Giren: ${item.entered_by}`, "ok"), item.confirmed_by && chip(`Onaylayan: ${item.confirmed_by}`, "ok"))],
    ["Yayıncı", item.issuer],
    ["Lisans", item.license ? `${item.license}${item.holder ? ` · hak sahibi: ${item.holder}` : ""}` : null],
    ["Yapay zekâ", h("span", { class: "chips" },
      chip(use.ai_input === "y" ? "modele gidebilir" : "modele gönderilmez", use.ai_input === "y" ? "ok" : "warn"),
      chip(use.search === "y" ? "aranabilir" : "aranmaz", use.search === "y" ? "" : "warn"),
      chip(use.train === "y" ? "eğitimde kullanılabilir" : "eğitimde kullanılmaz", ""))],
    ["Kişisel veri", PERSONAL_DATA[item.personal_data] ?? item.personal_data],
    item.valid_from || item.valid_to ? ["Geçerlilik", `${item.valid_from ?? "…"} → ${item.valid_to ?? "…"}${item.current === false ? " (şu an geçerli değil)" : ""}`] : undefined,
    item.notices?.length ? ["Notlar", h("ul", { class: "small" }, item.notices.map((n) => h("li", { text: n })))] : undefined,
  ];
}

export function acceptRows(pub) {
  if (!pub) return [["Kabul", "Bu pasajın sürümü için yayın kaydı yok (not ya da eski kayıt)."]];
  const a = pub.acceptance || {};
  const kind = pick(ACCEPT, a.kind);
  return [
    ["Kabul türü", h("span", null, chip(kind.label, kind.tone), a.legacy && chip("eski kayıt", "warn"))],
    ["Kabul eden", a.by],
    ["Kabul zamanı", when(a.at ?? pub.published_at)],
    ["Ne demek", ACCEPT[a.kind]?.note],
    ["Yayın yolu", CHANNEL[pub.channel] ?? pub.channel ?? null],
    pub.issuer_key ? ["Gönderen anahtar", mono(short(pub.issuer_key, 18), pub.issuer_key)] : undefined,
    pub.sequence != null ? ["Sürüm sırası", String(pub.sequence)] : undefined,
    ["Sürüm", mono(short(pub.content_id, 14), pub.content_id)],
  ];
}

const STATUS = { current: ["Güncel sürümde aynen duruyor", "ok"], moved: ["Güncel sürümde taşındı", "warn"], stale: ["Eskidi: güncel sürümde yok", "bad"] };

export async function openPassage(persona, handle) {
  const ref = parseHandle(handle);
  const box = h("div", null, loading());
  openPanel(ref.path || "Kaynak", box);
  const ctrl = (current = new AbortController());
  try {
    const r = await core(persona).get("citation", { handle }, ctrl.signal);
    const [stText, stTone] = STATUS[r.status] || [r.status, ""];
    clear(box).append(
      h("div", { class: "stack" },
        h("div", null, h("h3", { text: "Pasaj" }), h("div", { class: "passage", text: r.text ?? "(metin modele gösterilmez)" })),
        h("div", null, h("h3", { text: "Yeri" }), kv([
          ["Kitap", ref.book], ["Dosya", mono(ref.path)], ["Satır", r.line != null ? String(r.line) : r.page != null ? `sayfa ${r.page}` : null],
          ["Durum", chip(stText, stTone)], r.moved_to ? ["Yeni yeri", mono(r.moved_to)] : undefined,
        ])),
        h("div", null, h("h3", { text: "Kim yazdı, hangi haklarla" }), kv(ownerRows(r.item))),
        h("div", null, h("h3", { text: "Kim kabul etti" }), kv(acceptRows(r.publication))),
        h("p", { class: "small faint" }, `Okuyan: ${PERSONA[persona]?.short ?? persona}. Aynı pasaj başka kullanıcıda 403 verebilir.`),
      ));
  } catch (e) {
    if (!isAbort(e)) clear(box).append(errorState(e));
  }
}
