import { runAsk } from "../answer.js";
import { h, clear } from "../ui.js";

// A question box. Used by "Kaynaklı cevap" and (with two personas) by "Kimin gözünden".
export async function samples() {
  try {
    const r = await fetch("static/sorular.json", { cache: "no-cache" });
    return r.ok ? await r.json() : [];
  } catch { return []; }
}

let last = "";

export default {
  id: "cevap",
  title: "Kaynaklı cevap",
  group: "Oku ve sor",
  persona: true,
  proves: "Her cevap numaralı bir kaynağa dayanır. Numaraya tıkla: pasajı, kimin yazdığını ve kimin kabul ettiğini gör. Hakları izin vermeyen kaynak modele hiç gitmez.",
  async render({ root, persona, signal }) {
    const input = h("textarea", { id: "q", maxlength: "1000", rows: "3", placeholder: "Bir soru yaz, örneğin: Kişisel veriler ne kadar saklanır?", "aria-label": "Soru" });
    input.value = last;
    const result = h("div", { "aria-live": "polite" });
    const go = h("button", { class: "btn", type: "submit" }, "Sor");
    const ask = () => {
      const q = input.value.trim();
      if (!q) { input.focus(); return; }
      last = q;
      runAsk(result, persona, q, signal);
    };
    const chips = h("div", { class: "samples" }, h("span", { class: "small muted", text: "Deneyebileceklerin:" }));
    samples().then((list) => list.forEach((q) => chips.append(h("button", { class: "sample", type: "button", on: { click: () => { input.value = q; ask(); } } }, q))));
    root.append(h("div", { class: "stack" },
      h("form", { class: "ask-form section", on: { submit: (e) => { e.preventDefault(); ask(); } } }, input, h("div", { class: "row" }, go, chips)),
      result));
    if (last) ask();
  },
};
