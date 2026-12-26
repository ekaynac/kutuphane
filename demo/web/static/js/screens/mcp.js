import { own } from "../api.js";
import { h, clear, chip, mono, copyButton, loading, empty, errorState, isAbort } from "../ui.js";

export default {
  id: "mcp",
  title: "Ajan bağlantısı (MCP)",
  group: "Ajanlar",
  persona: false,
  proves: "Aynı kütüphane, ajanların konuştuğu MCP protokolüyle de açılır. Ajan insanla aynı kapıdan, aynı haklarla girer; araç listesi sürümle birlikte değişir, sürpriz yok.",
  async render({ root, signal }) {
    root.append(loading());
    let data;
    try { data = await own("mcp/araclar", null, signal); }
    catch (e) {
      if (!isAbort(e)) clear(root).append(h("div", { class: "stack" }, errorState(e), connect()));
      return;
    }
    clear(root).append(h("div", { class: "stack" },
      h("section", { class: "section" },
        h("div", { class: "sec-head" }, h("h2", { text: "Araçlar" }), h("span", { class: "small muted" }, `${data.tools.length} araç · protokol ${data.protocol} · demo asistanın gördüğü liste`)),
        data.tools.length ? data.tools.map(toolView) : empty("Araç listesi boş")),
      connect()));
  },
};

function toolView(t) {
  const props = Object.entries(t.inputSchema?.properties || {});
  const required = new Set(t.inputSchema?.required || []);
  const [first, ...rest] = String(t.description || "").split(/\n\s*\n/).map((x) => x.replace(/\s*\n\s*/g, " ").trim());
  return h("article", { class: "tool" },
    h("h3", { text: t.name }),
    h("div", { class: "desc", text: first || "(açıklama yok)" }),
    rest.length ? h("details", null, h("summary", { text: "Tam açıklama" }), h("div", { class: "desc", text: rest.join("\n\n") })) : null,
    props.length ? h("details", null, h("summary", { text: `Girdiler (${props.length})` }),
      h("div", { class: "table-wrap" }, h("table", null, h("thead", null, h("tr", null, ["Ad", "Tür", "Zorunlu", "Açıklama"].map((x) => h("th", { text: x })))),
        h("tbody", null, props.map(([name, p]) => h("tr", null, h("td", null, mono(name)), h("td", null, mono(typeLabel(p))), h("td", null, required.has(name) ? chip("evet", "info") : "—"), h("td", { class: "small", text: p.description || p.title || "" }))))))) : null);
}

function typeLabel(p) {
  if (p.type) return Array.isArray(p.type) ? p.type.join("|") : p.type === "array" ? `liste<${p.items?.type ?? "?"}>` : p.type;
  if (p.anyOf) return p.anyOf.map((x) => x.type ?? "?").join(" | ");
  return "?";
}

const URL_PLACEHOLDER = "https://KUTUPHANE-ADRESI/mcp";
const JSON_CONFIG = JSON.stringify({ mcpServers: { kutuphane: { type: "http", url: URL_PLACEHOLDER, headers: { Authorization: "Bearer <KENDI-ERISIM-JETONUN>" } } } }, null, 2);
const CLI_CONFIG = `claude mcp add --transport http kutuphane ${URL_PLACEHOLDER} \\\n  --header "Authorization: Bearer <KENDI-ERISIM-JETONUN>"`;

function connect() {
  return h("section", { class: "section stack" },
    h("div", { class: "sec-head" }, h("h2", { text: "Claude'a bağla" })),
    h("p", { class: "muted", text: "Kendi kurulumunda adresi ve jetonu kendi değerlerinle değiştir. Jeton kimlik sağlayıcından gelir; kütüphane sabit anahtar kabul etmez. Bu vitrinde gerçek bir adres ya da jeton yoktur." }),
    h("div", null, h("div", { class: "row small muted" }, "Komut satırı", copyButton(CLI_CONFIG)), h("pre", { class: "code", text: CLI_CONFIG })),
    h("div", null, h("div", { class: "row small muted" }, "ya da .mcp.json", copyButton(JSON_CONFIG)), h("pre", { class: "code", text: JSON_CONFIG })));
}
