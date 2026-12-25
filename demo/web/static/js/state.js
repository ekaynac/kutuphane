// The persona that the reading screens use. It is kept for the tab.
const KEY = "kutuphane-vitrin-persona";
export const READERS = ["ayse", "misafir"];

let value = READERS.includes(sessionStorage.getItem(KEY)) ? sessionStorage.getItem(KEY) : "ayse";
const listeners = new Set();

export const getPersona = () => value;
export function setPersona(next) {
  if (!READERS.includes(next) || next === value) return;
  value = next;
  sessionStorage.setItem(KEY, next);
  for (const fn of listeners) fn(next);
}
export function onPersona(fn) { listeners.add(fn); return () => listeners.delete(fn); }
