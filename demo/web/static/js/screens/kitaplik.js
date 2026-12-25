import { core, filePath } from "../api.js";
import { ACCEPT, CHANNEL, ORIGIN, PERSONAL_DATA, pick } from "../labels.js";
import { h, clear, chip, mono, when, bytes, short, loading, empty, errorState, isAbort, kv } from "../ui.js";

const MANIFEST = "kstd.yaml"; // the rights file of a book: it describes the other files and has no rights of its own

export default {
  id: "kitaplik",
  title: "Kitaplık",
  group: "Oku ve sor",
  persona: true,
  proves: "Her kitabın bir sahibi ve bir kabul kaydı var: kim, ne zaman, hangi yolla yayınladı; lisansı ve yapay zekâ izni ne. Kullanıcı yalnızca okuma hakkı olan kitapları görür.",
  async render({ root, persona, signal }) {
    const c = core(persona);
    root.append(loading());
    let books;
    try {
      books = (await c.get("books", null, signal)).books;
    } catch (e) {
      if (!isAbort(e)) clear(root).append(errorState(e));
      return;
    }
    clear(root);
    if (!books.length) { root.append(empty("Okunabilir kitap yok", "Bu kullanıcının hiçbir kitapta okuma hakkı yok.")); return; }

    const detail = h("div", { "aria-live": "polite" });
    const tbody = h("tbody");
    const select = (b, row) => {
      tbody.querySelectorAll("tr").forEach((r) => r.classList.toggle("selected", r === row));
      showBook(detail, c, b, signal);
    };
    for (const b of books) {
      const row = h("tr", null,
        h("td", null, h("button", { class: "btn link", type: "button", on: { click: () => select(b, row) } }, b.title || b.book), h("div", { class: "small faint mono", text: b.book })),
        h("td", null, chip(b.kind === "journal" ? "defter" : "kitap", b.kind === "journal" ? "agent" : "")),
        h("td", null, b.content_id ? mono(short(b.content_id, 8), b.content_id) : "—"),
        h("td", { class: "nowrap" }, b.publication ? when(b.publication.published_at) : "—"),
        h("td", null, acceptCell(b.publication)),
        h("td", null, b.publication ? CHANNEL[b.publication.channel] ?? "eski kayıt" : "—"));
      tbody.append(row);
    }
    root.append(h("div", { class: "stack" },
      h("div", { class: "table-wrap" }, h("table", null,
        h("thead", null, h("tr", null, ["Kitap", "Tür", "Sürüm", "Yayın zamanı", "Kabul kaydı", "Yayın yolu"].map((t) => h("th", { text: t })))), tbody)),
      detail));
    const first = books.find((b) => b.kind !== "journal") || books[0];
    select(first, tbody.children[books.indexOf(first)]);
  },
};

function acceptCell(pub) {
  if (!pub) return h("span", { class: "faint" }, "defterde kabul akışı yok");
  const a = pub.acceptance || {};
  const kind = pick(ACCEPT, a.kind);
  return h("div", null, chip(kind.label, kind.tone), h("div", { class: "small muted" }, [a.by, a.at && `· ${when(a.at)}`].filter(Boolean).join(" ")));
}

async function allFiles(c, slug, signal) {
  const out = { files: [], head: null };
  let cursor;
  for (let page = 0; page < 6; page++) {
    const r = await c.get(`books/${encodeURIComponent(slug)}/files`, { limit: 500, cursor }, signal);
    out.head ??= r;
    out.files.push(...r.files);
    if (!r.next_cursor) break;
    cursor = r.next_cursor;
  }
  return out;
}

async function showBook(mount, c, b, signal) {
  clear(mount).append(loading());
  if (b.kind === "journal") {
    clear(mount).append(h("section", { class: "section" }, h("h2", { text: b.title || b.book }),
      h("p", { class: "muted" }, "Bu bir ajan defteri: dosyası değil, notları var. ", h("a", { href: "#/defter", text: "Ajan defterini aç" }), ".")));
    return;
  }
  try {
    const { files, head } = await allFiles(c, b.book, signal);
    const licenses = new Map();
    const content = files.filter((f) => f.path !== MANIFEST);
    for (const f of content) { const l = f.item?.license ?? "belirtilmemiş"; licenses.set(l, (licenses.get(l) || 0) + 1); }
    const noAi = content.filter((f) => !f.erased && f.item && f.item.ai_use?.ai_input !== "y").length;
    const erased = files.filter((f) => f.erased).length;
    const viewer = h("div", { "aria-live": "polite" });
    clear(mount).append(h("section", { class: "section stack" },
      h("div", { class: "sec-head" }, h("h2", { text: b.title || b.book }), h("span", { class: "small muted", text: `${files.length} dosya` })),
      kv([
        ["Sürüm", mono(head.content_id)],
        ["Kabul", acceptCell(head.publication ?? b.publication)],
        head.publication?.issuer_key ? ["Gönderen anahtar", mono(short(head.publication.issuer_key, 18), head.publication.issuer_key)] : undefined,
        ["Lisanslar", h("span", { class: "chips" }, [...licenses].map(([l, n]) => chip(`${l} × ${n}`)))],
        ["Yapay zekâ girdisi", noAi ? chip(`${noAi} dosya modele gönderilmez`, "warn") : chip("tüm dosyalar modele gidebilir", "ok")],
        erased ? ["Yasal silme", h("span", null, chip(`${erased} dosya silindi`, "bad"), " ", h("a", { href: "#/silme", text: "Silme kayıtları" }))] : undefined,
      ]),
      filesTable(files, b.book, head.content_id, c, viewer, signal), viewer));
  } catch (e) {
    if (!isAbort(e)) clear(mount).append(errorState(e));
  }
}

function filesTable(files, book, contentId, c, viewer, signal) {
  if (!files.length) return empty("Dosya yok", "Bu sürümde dosya listelenmedi.");
  const rows = files.map((f) => {
    const item = f.item;
    const use = item?.ai_use || {};
    const origin = item ? pick(ORIGIN, item.origin) : null;
    if (f.path === MANIFEST) {
      return h("tr", null, h("td", null, mono(f.path)), h("td", { class: "num nowrap" }, bytes(f.size)), h("td", { class: "num" }, "—"),
        h("td", { colspan: "4" }, h("span", { class: "muted small" }, "Hak beyanı dosyası: diğer dosyaların kim tarafından yazıldığını, lisansını ve yapay zekâ iznini bildirir.")),
        h("td", null, h("button", { class: "btn ghost small", type: "button", on: { click: () => openFile(viewer, c, book, contentId, f, signal) } }, "Aç")));
    }
    return h("tr", null,
      h("td", null, mono(f.path), f.erased && h("div", null, chip("yasal silme", "bad"))),
      h("td", { class: "num nowrap" }, bytes(f.size)),
      h("td", { class: "num" }, f.passages ?? "—"),
      h("td", null, origin ? chip(origin.label, origin.tone) : chip("kstd yok", "warn")),
      h("td", null, item?.license ?? "—"),
      h("td", null, item ? chip(use.ai_input === "y" ? "gidebilir" : "gönderilmez", use.ai_input === "y" ? "ok" : "warn") : "—"),
      h("td", null, item ? PERSONAL_DATA[item.personal_data] ?? item.personal_data : "—"),
      h("td", null, h("button", { class: "btn ghost small", type: "button", on: { click: () => openFile(viewer, c, book, contentId, f, signal) } }, "Aç")));
  });
  return h("div", { class: "table-wrap" }, h("table", null,
    h("thead", null, h("tr", null, ["Dosya", "Boyut", "Pasaj", "Kim yazdı", "Lisans", "Modele", "Kişisel veri", ""].map((t, i) => h("th", { class: i === 1 || i === 2 ? "num" : "", text: t })))),
    h("tbody", null, rows)));
}

async function openFile(mount, c, book, contentId, f, signal) {
  clear(mount).append(loading());
  try {
    const text = await c.get(filePath(book, contentId, f.path), null, signal);
    const shown = typeof text === "string" ? text : JSON.stringify(text, null, 2);
    clear(mount).append(h("div", null, h("h3", { class: "small muted", text: f.path }), h("div", { class: "viewer", text: shown.length > 20000 ? `${shown.slice(0, 20000)}\n… (kısaltıldı)` : shown })));
  } catch (e) {
    if (!isAbort(e)) clear(mount).append(errorState(e));
  }
}
