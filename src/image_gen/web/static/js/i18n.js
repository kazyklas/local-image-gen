// Tiny i18n: strings come from the server in a JSON block (see web/strings.py).
const node = document.getElementById("i18n");
const strings = node ? JSON.parse(node.textContent || "{}") : {};

export function t(key, vars = {}) {
  const template = Object.prototype.hasOwnProperty.call(strings, key) ? strings[key] : key;
  return template.replace(/\{(\w+)\}/g, (_, name) => (name in vars ? String(vars[name]) : ""));
}
