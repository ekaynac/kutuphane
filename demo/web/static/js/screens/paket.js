import { own } from "../api.js";
import { ACCEPT, CHANNEL, PACKAGE_STATUS, pick } from "../labels.js";
import { h, clear, chip, mono, when, bytes, short, kv, loading, empty, errorState, notice, isAbort } from "../ui.js";

export default {
  id: "paket",
  title: "İmzalı paket",
  group: "Ajanlar",
  persona: false,
  proves: "Dışarıdan gelen içerik imzasız yayınlanmaz: gönderenin anahtarı, alındığı an, kimin ya da hangi politikanın karar verdiği ve kabulün türü adım adım kayıtlıdır.",
  async render({ root, signal }) {
    const mount = h("div", { "aria-live": "polite" });
    root.append(mount);
    const load = async (id) => {
      clear(mount).append(loading());
      try {
        const story = await own("hikaye/paket", id ? { id } : null, signal);
        clear(mount).append(view(story, load));
      } catch (e) {
        if (!isAbort(e)) clear(mount).append(errorState(e, () => load(id)));
      }
    };
    load();
  },
};

function view(s, load) {
  const imp = s.import;
  if (!imp) return empty("Örnek paket bulunamadı", "Veri hazırlanırken paket henüz alınmamış olabilir; birkaç dakika sonra yeniden dene.");
  const m = imp.manifest || {};
  const pub = s.publication;
  const key = s.trusted_key;
  const attested = m.accepted_by;
  const acceptKind = pub?.acceptance;
  const decider = pub?.approved_by ?? imp.decided_by;
  const rejected = imp.status === "rejected";

  const steps = [
    step("İmzalı paket hazırlandı", "Gönderici, dosyaların özetini ve kendi anahtarının imzasını pakete koydu. İçerik sonradan değişirse imza tutmaz.", false,
      kv([
        ["Gönderen anahtar", imp.issuer ? mono(imp.issuer) : null],
        ["Güvenilen anahtar", key ? h("span", null, key.name, " · ekleyen ", mono(key.added_by), " · ", when(key.added_at), key.revoked_at ? chip("iptal edildi", "bad") : chip("geçerli", "ok")) : h("span", { class: "faint" }, "bu anahtar güvenilenler listesinde değil")],
        ["Kitap", m.title ? `${m.title} (${imp.book})` : imp.book],
        ["Sürüm sırası", imp.sequence != null ? String(imp.sequence) : null],
        ["Paket zamanı", m.created_at ? when(m.created_at) : null],
        ["Dosya sayısı", m.files ? String(m.files.length) : null],
      ])),
    step("Alındı ve denetlendi", "Çekirdek imzayı, her dosyanın özetini ve içerik numarasını denetledi; eski bir sürümün yeniden gönderilmesini (tekrar saldırısı) reddetti.", rejected,
      kv([
        ["Alındığı an", when(imp.received_at)],
        ["Durum", chip(PACKAGE_STATUS[imp.status] ?? imp.status, rejected ? "bad" : imp.status === "published" ? "ok" : "info")],
        imp.submitted_channel ? ["Gönderim", `${imp.submitted_channel.toUpperCase()} · ${imp.submitted_by ?? ""}`.trim()] : undefined,
        rejected ? ["Ret nedeni", imp.reasons?.length ? h("ul", null, imp.reasons.map((r) => h("li", { text: r }))) : null] : undefined,
        ["Bulgular", imp.findings?.length ? h("ul", { class: "small" }, imp.findings.map((f) => h("li", null, mono(f.path), ` · ${f.kind}${f.note ? `: ${f.note}` : ""}`))) : chip("temiz: kişisel veri, talimat ya da gizli anahtar bulunmadı", "ok")],
        imp.diff ? ["Değişiklik", `${imp.diff.added?.length ?? 0} eklendi · ${imp.diff.changed?.length ?? 0} değişti · ${imp.diff.removed?.length ?? 0} kalktı`] : undefined,
      ])),
    step("Karar", "Paketi bir insan ya da küratörün önceden verdiği bir politika kabul eder. İkisi aynı şey değildir ve ayrı kaydedilir.", rejected,
      decisionView(s, attested, acceptKind, decider, imp)),
    step("Yayınlandı", "Kabul edilen sürüm kitabın güncel sürümü olur. Eski sürümler silinmez.", !pub,
      pub ? kv([
        ["Yayın zamanı", when(pub.published_at)],
        ["Yol", CHANNEL[pub.channel] ?? pub.channel],
        ["Sürüm", mono(short(pub.content_id, 14), pub.content_id)],
        ["Güncel mi", s.current_content === pub.content_id ? chip("evet, kitabın güncel sürümü", "ok") : chip("daha yeni bir sürüm var", "warn")],
        policyDoc(s) ? ["Politika", `hassasiyet: ${policyDoc(s).sensitivity ?? "—"} · çıkış: ${policyDoc(s).egress ?? "—"} · koruma: ${policyDoc(s).protection ?? "—"}`] : undefined,
      ]) : h("p", { class: "muted" }, "Henüz yayınlanmadı.")),
    step("Kabul kaydı", "Kabulün türü, kim tarafından ve ne zaman yapıldığı kitabın her okunuşunda görünür. Türler birbirine karıştırılmaz.", !pub,
      pub ? acceptanceView(pub) : h("p", { class: "muted" }, "Yayın olmadığı için kabul kaydı da yok.")),
  ];

  return h("div", { class: "stack" },
    s.imports?.length > 1 ? h("div", { class: "row" }, h("span", { class: "small muted", text: "Bu kitaba gelen paketler:" }),
      s.imports.map((i) => h("button", { class: `btn ${i.id === imp.id ? "" : "ghost"} small`, type: "button", on: { click: () => load(i.id) } }, `#${i.id} · ${PACKAGE_STATUS[i.status] ?? i.status}`))) : null,
    h("div", { class: "split" },
      h("section", { class: "section" }, h("h2", { text: "Adım adım" }), h("ol", { class: "steps" }, steps)),
      filesView(m)));
}

const policyDoc = (s) => s.policy ?? s.use_policies?.[0]?.policy ?? s.import?.manifest?.policy_suggestion;

function step(title, what, off, body) {
  return h("li", { class: `step${off ? " off" : ""}` }, h("h3", { text: title }), h("p", { class: "what", text: what }), body);
}

function decisionView(s, attested, kind, decider, imp) {
  if (imp.status === "verified") return h("p", { class: "muted" }, "Karar bekliyor: bir küratör ya da politika henüz karar vermedi.");
  if (imp.status === "rejected") return kv([["Karar", chip("reddedildi", "bad")], ["Reddeden", decider]]);
  const rows = [["Karar veren", decider ? mono(decider) : null]];
  if (kind === "policy") rows.push(["Ne oldu", "Küratörün önceden koyduğu kalıcı politika yayınladı. Pakete tek tek bakan bir insan yok; bu yüzden kabul türü \"politika\" olarak ayrı yazılır."]);
  if (kind === "consumer_attested" || kind === "policy") {
    const p = s.use_policies?.[0];
    rows.push(["Kullanım politikası", p ? h("span", null, `#${p.id} · koyan `, mono(p.created_by), ` · ${when(p.created_at)} · `, p.attesters?.length ? ["beyan edebilenler: ", p.attesters.map((a) => mono(a)).flatMap((x) => [x, " "])] : "beyan şartı yok (gözetimsiz politika)") : null]);
  }
  if (attested) rows.push(["Göndericinin imzalı beyanı", h("span", null, mono(attested.principal), ` · ${attested.at ? when(attested.at) : ""} · "${attested.record}"`)]);
  if (kind === "curator_passkey") rows.push(["İmza", "Küratörün geçiş anahtarıyla atılmış imza (kayıt numarası " + (s.publication?.act ?? "—") + ")"]);
  return kv(rows);
}

function acceptanceView(pub) {
  const kind = pick(ACCEPT, pub.acceptance);
  return h("div", { class: "stack" },
    kv([
      ["Tür", h("span", null, chip(kind.label, kind.tone), pub.acceptance_legacy ? chip("eski kayıt", "warn") : null)],
      ["Kabul eden", pub.approved_by ? mono(pub.approved_by) : null],
      ["Zaman", when(pub.published_at)],
      ["Ne demek", ACCEPT[pub.acceptance]?.note],
    ]),
    notice("info", "Vitrin notu", "Küratörün geçiş anahtarıyla canlı kabulü vitrinde çalışmaz (HTTPS ister). Burada gördüğün, tohum verisindeki kayıtlı örnektir."));
}

function filesView(m) {
  const lists = [["ai_generated", "Model ürettiği işaretli"], ["reviewed", "Model yardımıyla, insan inceledi"], ["tool_made", "Araç üretti"]]
    .map(([k, label]) => [label, m[k]]).filter(([, v]) => v && (Array.isArray(v) ? v.length : Object.keys(v).length));
  return h("section", { class: "section stack" }, h("h2", { text: "Paketin içeriği" }),
    m.files?.length ? h("div", { class: "table-wrap" }, h("table", null,
      h("thead", null, h("tr", null, [h("th", { text: "Dosya" }), h("th", { class: "num", text: "Boyut" }), h("th", { text: "Özet (SHA-256)" })])),
      h("tbody", null, m.files.map((f) => h("tr", null, h("td", null, mono(f.path)), h("td", { class: "num nowrap" }, bytes(f.size)), h("td", null, mono(short(f.sha256, 8), f.sha256))))))) : empty("Dosya listesi yok"),
    m.legal_basis ? kv([["Hukuki dayanak", [].concat(m.legal_basis).join(", ")]]) : null,
    m.human_confirmed && Object.keys(m.human_confirmed).length ? kv([["İnsan onayladı", h("ul", { class: "small" }, Object.entries(m.human_confirmed).map(([p, c]) => h("li", null, mono(p), ` · ${c.confirmed_by ?? c.entered_by ?? ""}`)))]]) : null,
    lists.length ? kv(lists.map(([label, v]) => [label, Array.isArray(v) ? v.map((p) => mono(p)).flatMap((x) => [x, " "]) : Object.keys(v).map((p) => mono(p)).flatMap((x) => [x, " "])])) : null,
    m.policy_suggestion ? kv([["Göndericinin önerdiği politika", `hassasiyet: ${m.policy_suggestion.sensitivity ?? "—"} · çıkış: ${m.policy_suggestion.egress ?? "—"}`]]) : null);
}
