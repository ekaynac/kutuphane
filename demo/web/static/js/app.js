// Shell: one navigation, a persona switch for the reading screens, a hash router.
import { own } from "./api.js";
import { PERSONA } from "./labels.js";
import { getPersona, setPersona, onPersona, READERS } from "./state.js";
import { h, clear, errorState, when, loading } from "./ui.js";
import cevap from "./screens/cevap.js";
import kitaplik from "./screens/kitaplik.js";
import karsilastir from "./screens/karsilastir.js";
import kayit from "./screens/kayit.js";
import defter from "./screens/defter.js";
import paket from "./screens/paket.js";
import akis from "./screens/akis.js";
import silme from "./screens/silme.js";
import mcp from "./screens/mcp.js";
import saglik from "./screens/saglik.js";
import { closePanel } from "./drawer.js";

const SCREENS = [cevap, kitaplik, karsilastir, kayit, silme, akis, defter, mcp, paket, saglik];
const GROUPS = ["Oku ve sor", "Kayıtlar", "Ajanlar", "Sistem"];
const main = document.getElementById("main");
const nav = document.getElementById("nav");
let ctrl = null;

function buildNav() {
  for (const g of GROUPS) {
    nav.append(h("h3", { text: g }));
    for (const s of SCREENS.filter((x) => x.group === g)) nav.append(h("a", { href: `#/${s.id}`, "data-id": s.id }, s.title));
  }
}

function personaSwitch() {
  const wrap = h("div", { class: "persona" }, h("span", { class: "persona-label", text: "Kimin gözünden:" }));
  const seg = h("div", { class: "seg", role: "group", "aria-label": "Kimin gözünden" });
  for (const p of READERS) {
    seg.append(h("button", { type: "button", "aria-pressed": String(p === getPersona()), on: { click: () => setPersona(p) } }, PERSONA[p].short));
  }
  wrap.append(seg);
  return wrap;
}

async function show() {
  ctrl?.abort();
  closePanel();
  ctrl = new AbortController();
  const id = location.hash.replace(/^#\//, "").split("?")[0] || SCREENS[0].id;
  const screen = SCREENS.find((s) => s.id === id) || SCREENS[0];
  nav.querySelectorAll("a").forEach((a) => (a.dataset.id === screen.id ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  nav.classList.remove("open");
  document.getElementById("nav-toggle").setAttribute("aria-expanded", "false");
  document.title = `${screen.title} · Kütüphane vitrin`;
  clear(main).append(h("div", { class: "page-head" },
    h("div", null, h("h1", { text: screen.title }), h("p", { class: "proves", text: screen.proves })),
    screen.persona ? personaSwitch() : null));
  const body = h("div");
  main.append(body);
  try {
    await screen.render({ root: body, persona: getPersona(), signal: ctrl.signal });
  } catch (e) {
    if (e?.name !== "AbortError") { console.error(e); clear(body).append(errorState(e)); }
  }
}

document.getElementById("nav-toggle").addEventListener("click", (e) => {
  const open = nav.classList.toggle("open");
  e.currentTarget.setAttribute("aria-expanded", String(open));
});
window.addEventListener("hashchange", () => { show(); main.focus({ preventScroll: true }); });
onPersona(() => show());

own("durum").then((d) => {
  if (d.ready?.next_reset) document.getElementById("banner-reset").textContent = `Sonraki sıfırlama: ${when(d.ready.next_reset)}.`;
}).catch(() => {});

buildNav();
show();
