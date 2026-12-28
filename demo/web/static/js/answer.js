// Ask a question as one persona and show the answer with its numbered sources.
import { ask, core, parseHandle } from "./api.js";
import { openPassage } from "./drawer.js";
import { ORIGIN, PERSONA, pick } from "./labels.js";
import { h, clear, chip, mono, progress, errorState, notice, isAbort } from "./ui.js";

const RETRIEVAL = { ok: "tamam", skipped: "atlandı", failed: "başarısız" };
const STAGE = { embedding: "anlamsal arama", translation: "çeviri", rerank: "yeniden sıralama" };

export async function runAsk(mount, persona, question, signal) {
  const status = h("span", { text: "Soru gönderildi…" });
  clear(mount).append(h("div", { class: "progress", role: "status" }, h("span", { class: "spinner" }), status));
  // The search shows which passages came up but were never given to the model.
  const found = core(persona).get("search", { q: question, k: 8 }, signal).catch((e) => ({ failed: e }));
  try {
    const answer = await ask(persona, question, {
      signal,
      onStatus: (state, ms) => {
        // a job is "queued" for a moment also when nobody else asks
        const text = state === "queued" && ms < 3000 ? "Soru gönderildi" : state === "queued" || state === "waiting" ? "Model yoğun, sırada" : "Model cevabı hazırlıyor";
        status.textContent = `${text} · ${Math.round(ms / 1000)} sn`;
      },
    });
    clear(mount).append(answerView(answer, found, persona));  // the search may still wait for the model
  } catch (e) {
    if (isAbort(e)) return;
    clear(mount).append(errorState(e, () => runAsk(mount, persona, question, signal)));
  }
}

function withheldHits(search) {
  return (search?.results || []).filter((r) => r.withheld || (r.item && r.item.ai_use?.ai_input !== "y"));
}

/** `found` is the promise of the search (its value has `failed` when it failed); its part of the view comes later. */
export function answerView(answer, found, persona) {
  const sources = answer.evidence || [];
  const byN = new Map(sources.map((s) => [s.n, s]));
  const root = h("div", { class: "stack" });

  if (answer.status === "not_in_library") {
    root.append(notice("info", "Kütüphanede bu sorunun cevabı yok",
      `${PERSONA[persona]?.short ?? persona} için okunabilen kaynaklarda dayanak bulunamadı. Model uydurmak yerine "yok" dedi.`));
  } else {
    root.append(h("div", { class: "answer-stack" }, h("div", { class: "row small muted" }, chip("Cevaplandı", "ok"), `${sources.length} kaynak`),
      h("p", { class: "answer-body" }, citeBody(answer.body || "", byN, persona))));
  }

  if (sources.length) {
    root.append(h("div", null, h("h3", { text: "Kaynaklar" }), h("ol", { class: "sources" }, sources.map((s) => sourceRow(s, persona)))));
  }

  const withheld = h("div", { role: "status" }, h("p", { class: "small muted" }, "Modele verilmeyen kaynaklar denetleniyor… Model yoğunsa bu birkaç dakika sürebilir."));
  root.append(withheld);
  found.then((search) => withheld.replaceChildren(withheldView(search)));

  const stages = Object.entries(answer.retrieval || {}).map(([k, v]) => `${STAGE[k] ?? k}: ${RETRIEVAL[v] ?? v}`);
  root.append(h("p", { class: "small faint" }, answer.id && ["Cevap kaydı ", mono(answer.id), ". "], stages.length ? `Arama aşamaları: ${stages.join(" · ")}. ` : "",
    h("a", { href: "#/kayit", text: "Model çağrı kayıtları" }), "."));
  return root;
}

function withheldView(search) {
  if (search?.failed) return notice("warn", "Modele verilmeyen kaynaklar kontrol edilemedi", search.failed.message);
  const skipped = withheldHits(search);
  if (skipped.length) {
    return h("div", { class: "withheld" },
      h("strong", { text: `${skipped.length} kaynak modele gönderilmedi` }),
      h("div", { class: "small", text: "Bu dosyalar arama sonucunda çıktı, ama hakları yapay zekâ girdisine izin vermediği için cevabı yazan modele verilmedi." }),
      h("ul", null, skipped.map((r) => h("li", null, mono(parseHandle(r.citation).path), " ", h("span", { class: "small muted" }, "(ai_input: n)")))));
  }
  return h("p", { class: "small muted" }, "Bu aramada modele verilmesi yasak bir kaynak çıkmadı.");
}

function citeBody(text, byN, persona) {
  const out = [];
  let last = 0;
  for (const m of text.matchAll(/\[(\d+)\]/g)) {
    out.push(text.slice(last, m.index));
    const n = Number(m[1]);
    const src = byN.get(n);
    out.push(src
      ? h("button", { class: "cite", type: "button", title: parseHandle(src.citation).path, "aria-label": `Kaynak ${n}`, on: { click: () => openPassage(persona, src.citation) } }, `${n}`)
      : m[0]);
    last = m.index + m[0].length;
  }
  out.push(text.slice(last));
  return out;
}

function sourceRow(s, persona) {
  const ref = parseHandle(s.citation);
  const origin = s.item ? pick(ORIGIN, s.item.origin) : null;
  return h("li", { class: "source" },
    h("span", { class: "n", text: `[${s.n}]` }),
    h("div", null,
      h("button", { class: "btn link path", type: "button", on: { click: () => openPassage(persona, s.citation) } }, ref.path),
      h("span", { class: "small muted" }, ` · ${ref.book}${s.line != null ? ` · satır ${s.line}` : ""}`),
      s.text && h("div", { class: "snippet", text: s.text }),
      h("div", { class: "who" }, origin && chip(origin.label, origin.tone), s.item?.license && chip(s.item.license), !s.item && chip("hak beyanı yok", "warn"))));
}
