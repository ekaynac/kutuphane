import { core } from "../api.js";
import { runAsk } from "../answer.js";
import { PERSONA } from "../labels.js";
import { h, chip, isAbort } from "../ui.js";
import { samples } from "./cevap.js";

const SIDES = ["ayse", "misafir"];
let last = "";

export default {
  id: "karsilastir",
  title: "Kimin gözünden",
  group: "Oku ve sor",
  persona: false,
  proves: "Aynı soru, iki kullanıcı: her biri yalnızca kendi okuma hakkı olan kaynaklardan cevap alır. Yetkisiz kaynak sessizce hiç görünmez.",
  async render({ root, signal }) {
    const input = h("textarea", { maxlength: "1000", rows: "2", "aria-label": "Soru", placeholder: "İkisine de aynı soruyu sor, örneğin: Maaş bantları nelerdir?" });
    input.value = last;
    const panels = Object.fromEntries(SIDES.map((p) => [p, { books: h("div", { class: "chips" }), out: h("div", { "aria-live": "polite" }) }]));
    const run = () => {
      const q = input.value.trim();
      if (!q) { input.focus(); return; }
      last = q;
      for (const p of SIDES) runAsk(panels[p].out, p, q, signal);
    };
    const chips = h("div", { class: "samples" }, h("span", { class: "small muted", text: "Deneyebileceklerin:" }));
    samples().then((list) => list.forEach((q) => chips.append(h("button", { class: "sample", type: "button", on: { click: () => { input.value = q; run(); } } }, q))));

    root.append(h("div", { class: "stack" },
      h("form", { class: "ask-form section", on: { submit: (e) => { e.preventDefault(); run(); } } }, input, h("div", { class: "row" }, h("button", { class: "btn", type: "submit" }, "İkisine de sor"), chips)),
      h("div", { class: "split" }, SIDES.map((p) => h("section", { class: "section stack", "aria-label": PERSONA[p].name },
        h("div", null, h("h2", { text: PERSONA[p].name }), h("div", { class: "small muted", text: `${PERSONA[p].role} · ${PERSONA[p].principal}` })),
        h("div", null, h("div", { class: "small muted", text: "Okuyabildiği kitaplar" }), panels[p].books),
        panels[p].out)))));

    for (const p of SIDES) {
      core(p).get("books", null, signal).then((r) => {
        panels[p].books.append(...r.books.map((b) => chip(b.title || b.book, b.kind === "journal" ? "agent" : "info")));
        if (!r.books.length) panels[p].books.append(h("span", { class: "faint", text: "hiçbiri" }));
      }).catch((e) => { if (!isAbort(e)) panels[p].books.append(h("span", { class: "faint", text: e.message })); });
    }
    if (last) run();
  },
};
